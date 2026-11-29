import os
import sys
import unittest
import urllib.parse
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from crawlers.threads.discover_threads import (  # noqa: E402
    month_windows,
    search_url,
    window_label,
)


class MonthWindowTests(unittest.TestCase):
    def test_two_month_windows_from_launch(self):
        windows = month_windows(date(2023, 7, 5), date(2024, 2, 10), 2)
        self.assertEqual([window_label(w) for w in windows], [
            "2023-07-05..2023-08-31",
            "2023-09-01..2023-10-31",
            "2023-11-01..2023-12-31",
            "2024-01-01..2024-02-10",
        ])

    def test_windows_cover_every_day_once(self):
        windows = month_windows(date(2023, 7, 5), date(2026, 11, 26), 2)
        for (_, last), (first, _) in zip(windows, windows[1:]):
            self.assertEqual((first - last).days, 1)
        self.assertEqual(windows[0][0], date(2023, 7, 5))
        self.assertEqual(windows[-1][1], date(2026, 11, 26))


class SearchUrlTests(unittest.TestCase):
    def test_no_window_has_no_date_params(self):
        query = urllib.parse.parse_qs(urllib.parse.urlparse(search_url("vinbus")).query)
        self.assertEqual(query["q"], ["vinbus"])
        self.assertNotIn("after_date", query)

    def test_window_params_are_widened_by_one_day(self):
        url = search_url("xe buýt điện", (date(2023, 9, 1), date(2023, 10, 31)))
        parsed = urllib.parse.urlparse(url)
        query = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(parsed.netloc, "www.threads.com")
        self.assertEqual(query["q"], ["xe buýt điện"])
        self.assertEqual(query["after_date"], ["2023-08-31"])
        self.assertEqual(query["before_date"], ["2023-11-01"])


if __name__ == "__main__":
    unittest.main()
