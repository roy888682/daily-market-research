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
            report = build_report(universe, AS_OF, client=FakeClient(), news_provider="gdelt")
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
                build_report(universe, AS_OF, client=FakeClient(news_failure=True), news_provider="gdelt")
            partial = caught.exception.report
            self.assertEqual(partial["status"], "validation_failed")
            self.assertFalse(partial["validation"]["passed"])
            self.assertEqual(partial["categories"]["stocks"], [])
            self.assertIn("검증 미완료", render_html(partial))

    def test_exclusion_names_the_failed_check_in_log_and_report(self):
        class StaleClient(FakeClient):
            def get_json(self, url, *, context):
                payload = super().get_json(url, context=context)
                if context.startswith("market:"):
                    payload["chart"]["result"][0]["indicators"]["quote"][0]["close"][-1] = None
                return payload
        with tempfile.TemporaryDirectory() as folder:
            universe = Path(folder) / "universe.json"
            self.make_universe(universe)
            events = []
            with self.assertRaises(ReportValidationError) as caught:
                build_report(universe, AS_OF, client=StaleClient(), news_provider="gdelt",
                             progress=lambda stage, details: events.append(details))
            excluded = [event for event in events if event.get("status") == "excluded"]
            self.assertEqual({event["detail"] for event in excluded}, {"stale_or_holiday_market_data"})
            self.assertEqual({item["detail"] for item in caught.exception.report["exclusions"]},
                             {"stale_or_holiday_market_data"})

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
            report = build_report(universe, AS_OF, client=LagClient(), news_provider="gdelt")
            self.assertEqual(report["news_coverage"]["covered_hours"], 167)
            for rows in report["categories"].values():
                self.assertEqual({row["news_articles"] for row in rows}, {1670})
                self.assertEqual({row["news_missing_trailing_hours"] for row in rows}, {1})
            self.assertIn("167시간", render_html(report))
            self.assertIn("후행 누락 1시간", render_markdown(report))

    def test_exhausted_news_rate_limit_opens_circuit_and_partial_can_be_saved(self):
        from market_report.data import DataError
        class RateLimitedClient(FakeClient):
            def __init__(self):
                self.failures = []
                self.news_calls = []
            def get_json(self, url, *, context):
                if context.startswith("news:"):
                    self.news_calls.append(context)
                    self.failures.append({"context": context, "reason": "http_429", "attempts": 3})
                    raise DataError("request exhausted")
                return super().get_json(url, context=context)
        with tempfile.TemporaryDirectory() as folder:
            universe = Path(folder) / "universe.json"
            self.make_universe(universe)
            client = RateLimitedClient()
            events = []
            with self.assertRaises(ReportValidationError) as caught:
                build_report(universe, AS_OF, client=client, progress=lambda stage, details: events.append((stage, details)), news_provider="gdelt")
            self.assertEqual(len(client.news_calls), 1)
            partial = caught.exception.report
            self.assertEqual(partial["status"], "validation_failed")
            self.assertFalse(partial["validation"]["passed"])
            self.assertTrue(partial["backend_failure"]["circuit_open"])
            self.assertEqual(partial["api_failures"][0]["attempts"], 3)
            self.assertTrue(any(stage == "api_failure" for stage, _ in events))
            paths = write_report(partial, Path(folder) / "partial")
            saved = json.loads(paths["json"].read_text(encoding="utf-8"))
            self.assertEqual(saved["backend_failure"]["reason"], "http_429")
            self.assertIn("검증 미완료", paths["html"].read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
