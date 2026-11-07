import json
import tempfile
import unittest
from pathlib import Path

from market_report.report import ReportValidationError, build_report, render_html, render_markdown, write_report
from test_data import AS_OF, chart_fixture, news_fixture


class FakeClient:
    failures = []

    def __init__(self, *, news_failure=False):
        self.news_failure = news_failure

    def get_json(self, url, *, context):
        if context.startswith("news:"):
            if self.news_failure:
                from market_report.data import DataError
                raise DataError("news unavailable")
            return news_fixture()
        payload = chart_fixture()
        payload["chart"]["result"][0]["meta"]["symbol"] = context.split(":", 1)[1]
        return payload


class ReportTests(unittest.TestCase):
    def make_universe(self, path):
        assets = [{"symbol": f"TEST{i}", "name": "<unsafe> & 테스트", "kind": "stock", "news_query": "test stock"} for i in range(3)]
        path.write_text(json.dumps({key: assets for key in ("commodities", "stocks", "industries")}), encoding="utf-8")

    def test_complete_report_has_nine_verified_rows_and_escaped_html(self):
        with tempfile.TemporaryDirectory() as folder:
            universe = Path(folder) / "universe.json"
            self.make_universe(universe)
            report = build_report(universe, AS_OF, client=FakeClient())
            self.assertEqual(report["status"], "validated")
            self.assertEqual(sum(map(len, report["categories"].values())), 9)
            self.assertIn("&lt;unsafe&gt;", render_html(report))
            self.assertNotIn("<unsafe>", render_html(report))
            self.assertIn("전체 인터넷", render_markdown(report))
            files = write_report(report, Path(folder) / "report")
            self.assertTrue(all(path.exists() for path in files.values()))
            self.assertFalse(any(Path(folder).rglob("*.tmp")))

    def test_missing_news_blocks_normal_report_instead_of_zero_fill(self):
        with tempfile.TemporaryDirectory() as folder:
            universe = Path(folder) / "universe.json"
            self.make_universe(universe)
            with self.assertRaises(ReportValidationError) as caught:
                build_report(universe, AS_OF, client=FakeClient(news_failure=True))
            partial = caught.exception.report
            self.assertEqual(partial["status"], "validation_failed")
            self.assertFalse(partial["validation"]["passed"])
            self.assertEqual(partial["categories"]["stocks"], [])
            self.assertIn("검증 미완료", render_html(partial))

    def test_news_lag_is_aligned_before_ranking_and_shown_in_email(self):
        class LagClient(FakeClient):
            def get_json(self, url, *, context):
                payload = super().get_json(url, context=context)
                if context == "news:TEST0":
                    payload["timeline"][0]["data"].pop()
                elif context.startswith("news:"):
                    payload["timeline"][0]["data"][-1]["value"] = 999
                return payload
        with tempfile.TemporaryDirectory() as folder:
            universe = Path(folder) / "universe.json"
            self.make_universe(universe)
            report = build_report(universe, AS_OF, client=LagClient())
            self.assertEqual(report["news_coverage"]["covered_hours"], 167)
            for rows in report["categories"].values():
                self.assertEqual({row["news_articles"] for row in rows}, {1670})
                self.assertEqual({row["news_missing_trailing_hours"] for row in rows}, {1})
            self.assertIn("167시간", render_html(report))
            self.assertIn("후행 누락 1시간", render_markdown(report))


if __name__ == "__main__":
    unittest.main()
