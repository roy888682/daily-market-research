import io
import json
import tempfile
import unittest
import urllib.error
import xml.etree.ElementTree as ET
from datetime import timedelta
from email.utils import format_datetime
from pathlib import Path

from market_report.data import DataError, HttpClient, google_news_url, parse_google_news_rss
from market_report.report import build_report, render_html, render_markdown
from test_data import AS_OF
import test_report


def rss_fixture(items=None):
    root = ET.Element("rss", version="2.0")
    channel = ET.SubElement(root, "channel")
    for data in (items if items is not None else [{"guid": "first", "link": "https://example.com/a", "pubDate": format_datetime(AS_OF - timedelta(days=1)), "title": "Market update"}]):
        item = ET.SubElement(channel, "item")
        for key, value in data.items():
            ET.SubElement(item, key).text = value
    return root


class RssTests(unittest.TestCase):
    def test_dates_duplicates_and_provenance(self):
        recent = format_datetime(AS_OF - timedelta(days=1))
        payload = rss_fixture([
            {"guid": "a", "link": "https://example.com/a?utm_source=x", "pubDate": recent, "title": "A"},
            {"guid": "a", "link": "https://example.com/a", "pubDate": recent, "title": "A duplicate"},
            {"guid": "different-guid", "link": "https://example.com/a", "pubDate": recent},
            {"guid": "old", "pubDate": format_datetime(AS_OF - timedelta(days=8))},
            {"guid": "future", "pubDate": format_datetime(AS_OF + timedelta(minutes=1))},
            {"guid": "at-end", "pubDate": format_datetime(AS_OF)},
            {"guid": "missing-date"},
            {"guid": "no-timezone", "pubDate": "Fri, 06 Nov 2026 00:00:00"},
            {"link": "https://example.com/b?id=1&utm_medium=x", "pubDate": recent, "title": "B"},
            {"link": "https://example.com/b?id=2", "pubDate": recent, "title": "C"},
        ])
        result = parse_google_news_rss(payload, AS_OF)
        self.assertEqual(result["news_articles"], 3)
        self.assertEqual(result["news_duplicate_items"], 2)
        self.assertEqual(result["news_old_items"], 1)
        self.assertEqual(result["news_future_or_end_boundary_items"], 2)
        self.assertEqual(result["news_invalid_date_items"], 2)
        self.assertEqual(len(result["news_evidence"]), 3)
        self.assertEqual(result["news_provider"], "google_news_rss")
        self.assertFalse(result["news_exhaustive_coverage"])
        self.assertNotIn("news_coverage_complete", result)

    def test_cap_and_missing_dates(self):
        payload = rss_fixture([{"guid": str(i), "pubDate": format_datetime(AS_OF - timedelta(hours=1))} for i in range(100)])
        result = parse_google_news_rss(payload, AS_OF)
        self.assertEqual(result["news_articles"], 100)
        self.assertTrue(result["news_capped"])
        self.assertEqual(result["news_cap"], 100)
        with self.assertRaisesRegex(DataError, "no_valid_publication_dates"):
            parse_google_news_rss(rss_fixture([{"guid": "a"}]), AS_OF)
        self.assertEqual(parse_google_news_rss(rss_fixture([]), AS_OF)["news_articles"], 0)

    def test_xml_fetch_retries_exactly_three_and_sanitizes(self):
        calls = []
        def fail(request, timeout):
            calls.append(request.full_url)
            raise urllib.error.URLError("private details")
        client = HttpClient(opener=fail, sleeper=lambda _: None)
        with self.assertRaises(DataError) as caught:
            client.get_xml(google_news_url("gold futures"), context="news:GC=F")
        self.assertEqual(len(calls), 3)
        self.assertNotIn("private", str(caught.exception))
        self.assertEqual(client.failures[0]["attempts"], 3)

    def test_xml_fetch_succeeds_on_google_allowlist(self):
        payload = ET.tostring(rss_fixture())
        client = HttpClient(opener=lambda request, timeout: io.BytesIO(payload))
        parsed = client.get_xml(google_news_url("gold futures"))
        self.assertEqual(parsed.tag, "rss")

    def test_default_report_uses_same_rss_provider_for_all_nine_rows(self):
        class RssClient(test_report.FakeClient):
            def get_xml(self, url, *, context):
                return rss_fixture()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "universe.json"
            test_report.ReportTests().make_universe(path)
            report = build_report(path, AS_OF, client=RssClient(), news_provider="google_news_rss")
            all_rows = [row for rows in report["categories"].values() for row in rows]
            self.assertEqual(len(all_rows), 9)
            self.assertEqual({row["news_provider"] for row in all_rows}, {"google_news_rss"})
            self.assertEqual(report["status"], "validated")
            self.assertNotIn("news_coverage", report)
            self.assertFalse(report["news_sampling"]["exhaustive"])
            self.assertTrue(all("news.google.com/rss/search" in row["news_source_url"] for row in all_rows))
            self.assertIn("Google News RSS", render_html(report))
            self.assertIn("고유 기사", render_markdown(report))
            self.assertIn("news.google.com/rss/search", render_html(report))


if __name__ == "__main__":
    unittest.main()
