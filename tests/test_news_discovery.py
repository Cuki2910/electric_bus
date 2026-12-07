"""VnExpress / Thanh Nien discovery: pagination, date window, unquoted hrefs."""

import unittest
from datetime import datetime, timezone
from unittest import mock

from crawlers.news.adapters import thanhnien, vnexpress
from crawlers.news.news_common import OUTLETS


def vx_page(*ids, quoted=False):
    q = '"' if quoted else ""
    return "<h3>" + "".join(
        f"<a href={q}https://vnexpress.net/bai-viet-{i}.html{q} title=x>t</a>" for i in ids) + "</h3>"


def tn_card(news_id, when):
    link = f"/bai-{news_id}.htm"
    return (f'<div class="box-category-item" data-id="{news_id}"><a href="{link}">x</a>'
            f'<div class="box-time" title="{when}">t</div></div>')


def tn_page(*cards):
    return "".join(cards)


def utc(y, m, d):
    return datetime(y, m, d, tzinfo=timezone.utc)


class VnExpressTests(unittest.TestCase):
    def run_discover(self, pages, **kwargs):
        urls = []

        def fake_fetch(url):
            urls.append(url)
            return pages[len(urls) - 1] if len(urls) <= len(pages) else vx_page()

        with mock.patch.object(vnexpress, "fetch_text", fake_fetch), \
             mock.patch.object(vnexpress.time, "sleep"):
            found = vnexpress.discover_urls(OUTLETS["vnexpress"], "xe buýt", kwargs.pop("max_results", 50), **kwargs)
        return found, urls

    def test_unquoted_and_quoted_links_are_both_found(self):
        found, _ = self.run_discover([vx_page(1000001, 1000002), vx_page(1000003, quoted=True)])
        self.assertEqual([u.rsplit("-", 1)[1] for u in found], ["1000001.html", "1000002.html", "1000003.html"])

    def test_pages_until_one_adds_nothing(self):
        found, urls = self.run_discover([vx_page(1000001), vx_page(1000001)])
        self.assertEqual(len(found), 1)
        self.assertEqual(len(urls), 2)  # page 2 repeated page 1, so it stopped
        self.assertIn("page=1", urls[0])
        self.assertIn("page=2", urls[1])

    def test_stops_at_max_results(self):
        found, urls = self.run_discover([vx_page(1000001, 1000002, 1000003), vx_page(1000004)], max_results=2)
        self.assertEqual(len(found), 2)
        self.assertEqual(len(urls), 1)

    def test_no_window_sends_zero_dates(self):
        _, urls = self.run_discover([vx_page(1000001)])
        self.assertIn("fromdate=0&todate=0", urls[0])

    def test_window_sends_epoch_seconds(self):
        _, urls = self.run_discover([vx_page(1000001)], since=utc(2022, 1, 1), until=utc(2022, 12, 31))
        self.assertIn(f"fromdate={int(utc(2022, 1, 1).timestamp())}&todate={int(utc(2022, 12, 31).timestamp())}", urls[0])

    def test_since_only_still_sends_a_todate(self):
        # live: fromdate with todate=0 returns nothing
        fromdate, todate = vnexpress._date_params(utc(2025, 1, 1), None)
        self.assertEqual(fromdate, int(utc(2025, 1, 1).timestamp()))
        self.assertGreater(todate, fromdate)

    def test_until_only_starts_from_zero(self):
        self.assertEqual(vnexpress._date_params(None, utc(2022, 12, 31))[0], 0)


class ThanhNienTests(unittest.TestCase):
    def run_discover(self, pages, **kwargs):
        urls = []

        def fake_fetch(url):
            urls.append(url)
            return pages[len(urls) - 1] if len(urls) <= len(pages) else ""

        with mock.patch.object(thanhnien, "fetch_text", fake_fetch), \
             mock.patch.object(thanhnien.time, "sleep"):
            found = thanhnien.discover_urls(OUTLETS["thanhnien"], "xe buyt", kwargs.pop("max_results", 50), **kwargs)
        return found, urls

    def test_pages_until_empty(self):
        found, urls = self.run_discover([
            tn_page(tn_card("180000000000000001", "2026-05-23T15:15:00")),
            tn_page(tn_card("180000000000000002", "2026-05-01T10:00:00")),
        ])
        self.assertEqual(len(found), 2)
        self.assertEqual(len(urls), 3)  # third page came back empty
        self.assertIn("/timelinesearch/xe%20buyt/1.htm", urls[0])
        self.assertIn("/2.htm", urls[1])

    def test_window_drops_cards_outside_it(self):
        found, _ = self.run_discover([
            tn_page(tn_card("180000000000000001", "2026-12-01T09:00:00"),   # after until
                    tn_card("180000000000000002", "2026-05-23T15:15:00"),   # inside
                    tn_card("180000000000000003", "2025-01-01T09:00:00")),  # before since
        ], since=utc(2026, 1, 1), until=utc(2026, 11, 30))
        self.assertEqual(len(found), 1)
        self.assertIn("180000000000000002", found[0])

    def test_stops_when_a_whole_page_is_older_than_since(self):
        found, urls = self.run_discover([
            tn_page(tn_card("180000000000000001", "2026-05-23T15:15:00")),
            tn_page(tn_card("180000000000000002", "2020-05-01T10:00:00")),
            tn_page(tn_card("180000000000000003", "2019-05-01T10:00:00")),
        ], since=utc(2026, 1, 1))
        self.assertEqual(len(found), 1)
        self.assertEqual(len(urls), 2)  # page 2 was all older, page 3 never fetched

    def test_only_in_window_cards_count_towards_max_results(self):
        found, _ = self.run_discover([
            tn_page(tn_card("180000000000000001", "2027-01-01T00:00:00"),
                    tn_card("180000000000000002", "2026-05-23T15:15:00"),
                    tn_card("180000000000000003", "2026-05-22T15:15:00")),
        ], since=utc(2026, 1, 1), until=utc(2026, 11, 30), max_results=2)
        self.assertEqual(len(found), 2)

    def test_stops_at_max_results(self):
        found, urls = self.run_discover([
            tn_page(tn_card("180000000000000001", "2026-05-23T15:15:00"),
                    tn_card("180000000000000002", "2026-05-22T15:15:00")),
            tn_page(tn_card("180000000000000003", "2026-05-21T15:15:00")),
        ], max_results=1)
        self.assertEqual(len(found), 1)
        self.assertEqual(len(urls), 1)

    def test_stops_at_first_page_with_only_old_format_articles(self):
        old = ('<div class="box-category-item" data-id="1"><a href="/bai-cu-1851429794.htm">x</a>'
               '<div class="box-time" title="2022-02-15T16:57:00">t</div></div>')
        found, urls = self.run_discover([
            tn_page(tn_card("180000000000000001", "2026-05-23T15:15:00")),
            tn_page(old, old),
            tn_page(tn_card("180000000000000003", "2026-05-01T10:00:00")),
        ])
        self.assertEqual(len(found), 1)
        self.assertEqual(len(urls), 2)  # page 2 had nothing in the supported format

    def test_card_without_a_parsable_date_is_kept(self):
        found, _ = self.run_discover([
            tn_page('<div class="box-category-item" data-id="1"><a href="/bai-180000000000000009.htm">x</a></div>'),
        ], since=utc(2026, 1, 1))
        self.assertEqual(len(found), 1)


if __name__ == "__main__":
    unittest.main()
