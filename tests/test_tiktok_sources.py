import unittest

from crawlers.electric_bus.queries import KEYWORDS, TIKTOK_KEYWORDS
from crawlers.tiktok import discover_tiktok as dt


class TikTokSourceTests(unittest.TestCase):
    def test_tiktok_keywords_extend_shared_list_unchanged(self):
        self.assertEqual(TIKTOK_KEYWORDS[:len(KEYWORDS)], KEYWORDS)
        self.assertEqual(len(TIKTOK_KEYWORDS), len({k.lower() for k in TIKTOK_KEYWORDS}))
        self.assertIn("tuyến E03", TIKTOK_KEYWORDS)
        self.assertNotIn("tuyến E03", KEYWORDS)

    def test_parse_years(self):
        self.assertEqual(dt._parse_years("2021-2025"), [2021, 2022, 2023, 2024, 2025])
        self.assertEqual(dt._parse_years("2021,2023"), [2021, 2023])

    def test_year_variants_follow_plain_keywords(self):
        sources = dt._build_sources(["xe buýt điện", "VinBus"], [2021, 2022])
        self.assertEqual([s["query"] for s in sources], [
            "xe buýt điện", "VinBus",
            "xe buýt điện 2021", "VinBus 2021",
            "xe buýt điện 2022", "VinBus 2022",
        ])
        self.assertEqual(len({s["label"] for s in sources}), len(sources))

    def test_full_run_size(self):
        sources = dt._build_sources(TIKTOK_KEYWORDS, dt._parse_years("2021-2025"))
        self.assertEqual(len(sources), len(TIKTOK_KEYWORDS) * 6)
        self.assertEqual(len({s["label"] for s in sources}), len(sources))

    def test_default_sources_have_no_years(self):
        self.assertEqual(len(dt.SOURCES), len(TIKTOK_KEYWORDS))


if __name__ == "__main__":
    unittest.main()
