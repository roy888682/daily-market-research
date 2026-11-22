import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import patch

from market_report.data import DataError, market_metrics
from market_report.mail import SMTPConfig, send_report
from market_report.report import build_report
from market_report.runner import run_pipeline
from market_report.sector_view import ALERT_CID
from test_data import AS_OF, chart_fixture
from test_mail import server
from test_rss import rss_fixture

UNIVERSE = Path(__file__).resolve().parents[1] / "config" / "universe.json"


class SectorClient:
    failures = []

    def __init__(self, *, missing=None, misaligned=None):
        self.missing = missing
        self.misaligned = misaligned

    def get_json(self, url, *, context):
        symbol = context.split(":", 1)[1]
        if symbol == self.missing:
            raise DataError("no price")
        payload = chart_fixture()
        chart = payload["chart"]["result"][0]
        chart["meta"]["symbol"] = symbol
        if symbol == self.misaligned:
            # Drop the anchor bar without removing any sessions from the
            # reporting window. The row remains useful without an ACWI delta.
            index = -6
            chart["timestamp"].pop(index)
            for values in chart["indicators"]["quote"][0].values():
                values.pop(index)
            chart["indicators"]["adjclose"][0]["adjclose"].pop(index)
        if symbol == "IXN":
            chart["indicators"]["adjclose"][0]["adjclose"][-1] *= 1.06
        return payload

    def get_xml(self, url, *, context):
        if context == "sector_news:IXN":
            return rss_fixture([
                {"guid": "unrelated", "link": "https://example.com/unrelated",
                 "pubDate": format_datetime(AS_OF - timedelta(hours=1)), "title": "Record bank earnings"},
                {"guid": "picks", "link": "https://example.com/picks",
                 "pubDate": format_datetime(AS_OF - timedelta(hours=2)), "title": "Best tech stocks to buy"},
                {"guid": "first", "link": "https://example.com/a",
                 "pubDate": format_datetime(AS_OF - timedelta(hours=3)), "title": "Tech stocks sell off"},
            ])
        return rss_fixture()


class SectorTests(unittest.TestCase):
    def test_sectors_show_missing_values_and_only_compare_matching_periods(self):
        report = build_report(UNIVERSE, AS_OF, client=SectorClient(missing="JXI", misaligned="IXP"),
                              news_provider="google_news_rss")
        sector = report["stock_sectors"]
        self.assertEqual(sector["total_count"], 11)
        self.assertEqual(sector["verified_count"], 10)
        self.assertEqual(sector["comparable_count"], 9)
        rows = {row["symbol"]: row for row in sector["rows"]}
        self.assertEqual(rows["JXI"]["status"], "unavailable")
        self.assertNotIn("return_pct", rows["JXI"])
        self.assertIsNone(rows["IXP"]["relative_pp"])
        self.assertGreater(rows["IXN"]["relative_pp"], 5)
        self.assertTrue(any("ACWI 상회" in reason for reason in rows["IXN"]["alert_reasons"]))
        self.assertEqual([article["link"] for article in rows["IXN"]["news_evidence"]], ["https://example.com/a"])

    def test_pipeline_sends_one_inline_animation_with_static_alert_text(self):
        smtp = server()
        config = SMTPConfig("sender@example.com", "mock-password")

        def mock_send(subject, text, html, *, config):
            return send_report(subject, text, html, config=config, smtp_factory=lambda _: smtp)

        with tempfile.TemporaryDirectory() as folder:
            result = run_pipeline(UNIVERSE, Path(folder), send=True,
                builder=lambda universe, **_: build_report(universe, AS_OF, client=SectorClient(),
                                                          news_provider="google_news_rss"),
                sender=mock_send, config_loader=lambda: config)
            self.assertEqual(result, 0)
            preview = (Path(folder) / "report.html").read_text(encoding="utf-8")
            self.assertIn("data:image/gif;base64,", preview)
            saved = json.loads((Path(folder) / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["stock_sectors"]["verified_count"], 11)
        message = BytesParser(policy=policy.default).parsebytes(smtp.data.call_args.args[0])
        html = message.get_body(("html",)).get_content()
        self.assertIn(f'src="cid:{ALERT_CID}"', html)
        self.assertIn("특이사항", html)
        self.assertIn("border-left:4px solid #b91c1c", html)
        images = [part for part in message.walk() if part.get_content_type() == "image/gif"]
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0]["Content-ID"], f"<{ALERT_CID}>")
        self.assertEqual(images[0].get_content_disposition(), "inline")
        self.assertTrue(images[0].get_payload(decode=True).startswith(b"GIF89a"))
        self.assertIn("[특이사항]", message.get_body(("plain",)).get_content())

    def test_published_us_holiday_and_early_close_preserve_valid_report_window(self):
        # November in New York is UTC-5. Use a fixed test zone without
        # requiring the optional Windows timezone package for offline tests.
        eastern = timezone(timedelta(hours=-5))
        as_of = datetime(2026, 11, 27, 13, 30, tzinfo=eastern)
        payload = chart_fixture()
        chart = payload["chart"]["result"][0]
        chart["meta"].update(exchangeName="PCX", exchangeTimezoneName="America/New_York")
        quote = chart["indicators"]["quote"][0]
        observed = []
        for offset in range(60, -1, -1):
            stamp = (as_of - timedelta(days=offset)).replace(hour=9, minute=30)
            if stamp.weekday() < 5 and stamp.date().isoformat() != "2026-11-26":
                observed.append(int(stamp.timestamp()))
        chart["timestamp"] = observed
        for values in quote.values():
            values[:] = values[:len(observed)]
        chart["indicators"]["adjclose"][0]["adjclose"] = quote["close"][:]
        asset = {"name": "Sector", "symbol": "TEST", "kind": "sector_etf", "news_query": ""}
        with patch("market_report.data.ZoneInfo", return_value=eastern):
            result = market_metrics(payload, asset, as_of)
            self.assertEqual(result["latest_session"], "2026-11-27")
            self.assertEqual(result["recent_sessions"], 4)
            self.assertEqual(result["freshness_method"], "published_us_equity_calendar")
            observed.pop(-2)
            for values in quote.values():
                values.pop(-2)
            chart["indicators"]["adjclose"][0]["adjclose"].pop(-2)
            with self.assertRaisesRegex(DataError, "missing_weekday"):
                market_metrics(payload, asset, as_of)
