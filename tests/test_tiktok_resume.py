"""--resume / .progress tests for the TikTok comment crawl, mirroring the Threads ones."""

import contextlib
import json
import os
import tempfile
import unittest
from unittest import mock

from crawlers.tiktok import crawl_tiktok as tt

URLS = [
    "https://www.tiktok.com/@a/video/1",
    "https://www.tiktok.com/@b/video/2",
    "https://www.tiktok.com/@c/video/3",
]


class ResumeStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = os.path.join(self.tmp.name, "tiktok_electric_bus_20261130_1100.jsonl")

    def tearDown(self):
        self.tmp.cleanup()

    def test_progress_path_sits_beside_jsonl(self):
        self.assertEqual(tt.progress_path_for(self.out), self.out[:-6] + ".progress")

    def test_missing_files_mean_nothing_done(self):
        self.assertEqual(tt.load_resume_state(self.out), (set(), set()))

    def test_progress_and_records_both_mark_done(self):
        with open(tt.progress_path_for(self.out), "w", encoding="utf-8") as f:
            f.write("https://www.tiktok.com/@a/video/1?lang=en\n")
        with open(self.out, "w", encoding="utf-8") as f:
            f.write(json.dumps({"id": "r1", "source_url": "https://www.tiktok.com/@b/video/2"}) + "\n")
            f.write('{"id": "r2", "source_u')  # line cut off by a hard kill
        done, ids = tt.load_resume_state(self.out)
        self.assertEqual(done, {"https://www.tiktok.com/@a/video/1", "https://www.tiktok.com/@b/video/2"})
        self.assertEqual(ids, {"r1"})


class ResumeRunTests(unittest.TestCase):
    """main() with the browser replaced by fakes."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.url_file = os.path.join(self.tmp.name, "urls.txt")
        with open(self.url_file, "w", encoding="utf-8") as f:
            f.write("\n".join(URLS) + "\n")
        self.crawled = []
        os.environ["TIKTOK_HANDLE_SALT"] = "salt"

    def tearDown(self):
        self.tmp.cleanup()

    def _main(self, argv, blocked_on=None, no_comments=()):
        def fake_crawl(page, collector, url, interactive, **kwargs):
            self.crawled.append(url)
            if url == blocked_on:
                raise tt.BlockedError("x")
            if url in no_comments:
                return [], 0, "no_comments"
            vid = url.rsplit("/", 1)[1]
            return [{"id": f"rec_{vid}", "source_url": url}], 1, "done"

        @contextlib.contextmanager
        def fake_launch(**kwargs):
            yield object(), object()

        with mock.patch.object(tt, "launch_context", fake_launch), \
             mock.patch.object(tt, "warmup_session"), \
             mock.patch.object(tt, "crawl_video_with_captcha_pause", fake_crawl), \
             mock.patch.object(tt.time, "sleep"):
            tt.main(["--url-file", self.url_file, "--output-dir", self.tmp.name, "--headless",
                     "--delay-min", "1", "--delay-max", "1"] + argv)

    def _jsonl(self):
        names = [n for n in os.listdir(self.tmp.name) if n.endswith(".jsonl")]
        self.assertEqual(len(names), 1)
        return os.path.join(self.tmp.name, names[0])

    def _read_ids(self, path):
        with open(path, encoding="utf-8") as f:
            return [json.loads(line)["id"] for line in f if line.strip()]

    def test_blocked_run_resumes_without_redoing_or_duplicating(self):
        self._main([], blocked_on=URLS[1])
        out = self._jsonl()
        self.assertEqual(self._read_ids(out), ["rec_1"])
        with open(tt.progress_path_for(out), encoding="utf-8") as f:
            self.assertEqual(f.read().split(), [URLS[0]])

        self.crawled.clear()
        self._main(["--resume", out])
        self.assertEqual(self.crawled, URLS[1:])  # the finished video is not crawled again
        self.assertEqual(self._read_ids(out), ["rec_1", "rec_2", "rec_3"])  # appended to the same file

    def test_video_without_comments_is_marked_done(self):
        self._main([], no_comments={URLS[0]})
        out = self._jsonl()
        with open(tt.progress_path_for(out), encoding="utf-8") as f:
            self.assertIn(URLS[0], f.read().split())
        self.crawled.clear()
        self._main(["--resume", out])
        self.assertNotIn(URLS[0], self.crawled)

    def test_max_videos_counts_after_skipping_done(self):
        self._main(["--max-videos", "1"])
        out = self._jsonl()
        self.crawled.clear()
        self._main(["--resume", out, "--max-videos", "1"])
        self.assertEqual(self.crawled, [URLS[1]])


if __name__ == "__main__":
    unittest.main()
