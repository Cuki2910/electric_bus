"""CAPTCHA pause tests for Threads, mirroring tests/test_tiktok_captcha.py."""

import unittest
from unittest import mock

from crawlers.threads import crawl_threads as ct
from crawlers.threads import threads_session as ts


class CaptchaPauseCrawlTests(unittest.TestCase):
    """crawl_post_with_captcha_pause: pause on demand, retry the post."""

    def _run(self, outcomes, interactive=True, solved=True, max_retries=None):
        calls = []

        def fake_crawl_post(page, url, **kwargs):
            calls.append(url)
            outcome = outcomes[len(calls) - 1]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        with mock.patch.object(ct, "crawl_post", fake_crawl_post), \
             mock.patch.object(ct, "solve_captcha_interactively", return_value=solved) as solve:
            try:
                result = ct.crawl_post_with_captcha_pause(object(), "u", interactive, max_retries=max_retries)
            except ct.BlockedError:
                result = "blocked"
        return result, calls, solve

    def test_no_block_no_prompt(self):
        result, calls, solve = self._run([("rec", "done")])
        self.assertEqual(result, ("rec", "done"))
        solve.assert_not_called()

    def test_block_then_solved_retries_post(self):
        result, calls, solve = self._run([ct.BlockedError("x"), ("rec", "done")])
        self.assertEqual(result, ("rec", "done"))
        self.assertEqual(len(calls), 2)
        solve.assert_called_once()

    def test_not_interactive_raises_without_prompt(self):
        result, calls, solve = self._run([ct.BlockedError("x")], interactive=False)
        self.assertEqual(result, "blocked")
        solve.assert_not_called()

    def test_unsolved_raises(self):
        result, calls, solve = self._run([ct.BlockedError("x")], solved=False)
        self.assertEqual(result, "blocked")
        self.assertEqual(len(calls), 1)

    def test_gives_up_after_max_retries(self):
        blocked = ct.BlockedError("x")
        result, calls, solve = self._run([blocked, blocked, blocked], max_retries=2)
        self.assertEqual(result, "blocked")
        self.assertEqual(len(calls), 3)
        self.assertEqual(solve.call_count, 2)


class _FakePage:
    """Stand-in page. ``blocked_sequence`` holds one boolean per block check (the first
    CAPTCHA selector is queried once per check); the last value repeats."""

    def __init__(self, blocked_sequence, url="https://www.threads.com/search?q=x"):
        self._blocked = list(blocked_sequence)
        self.checks = 0
        self.url = url

    def query_selector(self, selector):
        if selector != ts.CAPTCHA_SELECTORS[0]:
            return None
        self.checks += 1
        blocked = self._blocked.pop(0) if len(self._blocked) > 1 else self._blocked[0]
        return object() if blocked else None


class CaptchaPauseTests(unittest.TestCase):
    def test_no_block_returns_false_without_prompting(self):
        page = _FakePage([False])
        with mock.patch("builtins.input") as fake_input:
            self.assertFalse(ts.check_block_or_wait(page, interactive=True))
        fake_input.assert_not_called()

    def test_not_interactive_still_raises_on_captcha(self):
        page = _FakePage([True])
        with mock.patch("builtins.input") as fake_input:
            with self.assertRaises(ts.BlockedError):
                ts.check_block_or_wait(page, interactive=False)
        fake_input.assert_not_called()

    def test_interactive_captcha_solved_returns_true(self):
        page = _FakePage([True, False])
        with mock.patch("builtins.input", return_value=""):
            self.assertTrue(ts.check_block_or_wait(page, interactive=True))
        self.assertEqual(page.checks, 2)

    def test_interactive_unsolved_raises_blocked(self):
        page = _FakePage([True])
        with mock.patch("builtins.input", return_value=""):
            with self.assertRaises(ts.BlockedError):
                ts.check_block_or_wait(page, interactive=True)

    def test_challenge_url_counts_as_block(self):
        page = _FakePage([False], url="https://www.instagram.com/challenge/?next=/")
        with self.assertRaises(ts.BlockedError):
            ts.check_block_markers(page)

    def test_login_wall_is_not_paused(self):
        page = _FakePage([False], url="https://www.threads.com/login")
        with mock.patch("builtins.input") as fake_input:
            with self.assertRaises(ts.SessionExpiredError):
                ts.check_block_or_wait(page, interactive=True)
        fake_input.assert_not_called()

    def test_solve_gives_up_after_max_attempts(self):
        prompts = []
        solved = ts.solve_captcha_interactively(
            _FakePage([True]), input_fn=lambda prompt="": prompts.append(prompt), max_attempts=3)
        self.assertFalse(solved)
        self.assertEqual(len(prompts), 3)

    def test_solve_returns_false_when_no_console(self):
        def no_stdin(prompt=""):
            raise EOFError
        self.assertFalse(ts.solve_captcha_interactively(_FakePage([True]), input_fn=no_stdin))


if __name__ == "__main__":
    unittest.main()
