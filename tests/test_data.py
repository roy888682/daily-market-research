import io
import json
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone

from market_report.data import DataError, HttpClient, gdelt_url, market_metrics, parse_news_count, rank_rows

UTC = timezone.utc
AS_OF = datetime(2026, 11, 7, 0, 0, tzinfo=UTC)
ASSET = {"symbol": "TEST", "name": "테스트", "kind": "stock", "news_query": "test stock"}


def chart_fixture():
    days = []
    day = AS_OF.date() - timedelta(days=65)
    while day < AS_OF.date():
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    timestamps = [int(datetime.combine(day, datetime.min.time(), UTC).timestamp()) for day in days]
    q = {key: [] for key in ("open", "high", "low", "close", "volume")}
    for i, day in enumerate(days):
        close = 100 + i
        q["open"].append(close - 1)
        q["high"].append(close + 1)
        q["low"].append(close - 2)
        q["close"].append(close)
        q["volume"].append(200 if day > AS_OF.date() - timedelta(days=7) else 100)
    return {"chart": {"error": None, "result": [{
        "meta": {"symbol": "TEST", "exchangeTimezoneName": "UTC", "currency": "USD", "exchangeName": "TEST"},
        "timestamp": timestamps, "indicators": {"quote": [q], "adjclose": [{"adjclose": q["close"][:]}]}
    }]}}


def news_fixture(count=10):
    start = AS_OF - timedelta(days=7)
    return {"timeline": [{"series": "Article Count", "data": [
        {"date": (start + timedelta(hours=i)).strftime("%Y%m%dT%H%M%SZ"), "value": count, "norm": 1000}
        for i in range(168)
    ]}]}


class DataTests(unittest.TestCase):
    def test_weekly_return_and_volume_disjoint_baseline(self):
        result = market_metrics(chart_fixture(), ASSET, AS_OF)
        self.assertEqual(result["volume_ratio"], 2)
        self.assertEqual(result["baseline_sessions"], 20)
        self.assertEqual(result["recent_sessions"], 5)
        self.assertGreater(result["return_pct"], 0)

    def test_missing_volume_never_becomes_zero_or_estimate(self):
        payload = chart_fixture()
        payload["chart"]["result"][0]["indicators"]["quote"][0]["volume"] = [0] * len(payload["chart"]["result"][0]["timestamp"])
        with self.assertRaisesRegex(DataError, "zero_volume"):
            market_metrics(payload, ASSET, AS_OF)

    def test_unfinished_bar_is_excluded(self):
        payload = chart_fixture()
        r = payload["chart"]["result"][0]
        r["timestamp"].append(int(AS_OF.timestamp()))
        for key in ("open", "high", "low", "close", "volume"):
            r["indicators"]["quote"][0][key].append(999)
        r["indicators"]["adjclose"][0]["adjclose"].append(999)
        result = market_metrics(payload, ASSET, AS_OF)
        self.assertEqual(result["excluded_incomplete_sessions"], 1)
        self.assertNotEqual(result["last_close"], 999)

    def test_split_excludes_distorted_volume_window(self):
        payload = chart_fixture()
        payload["chart"]["result"][0]["events"] = {"splits": {"x": {"date": int((AS_OF - timedelta(days=2)).timestamp())}}}
        with self.assertRaisesRegex(DataError, "split_distorts"):
            market_metrics(payload, ASSET, AS_OF)

    def test_overnight_future_current_session_is_excluded(self):
        payload = chart_fixture()
        result = payload["chart"]["result"][0]
        result["meta"]["currentTradingPeriod"] = {"regular": {
            "start": int((AS_OF - timedelta(hours=6)).timestamp()),
            "end": int((AS_OF + timedelta(hours=16)).timestamp())}}
        result["timestamp"].append(int((AS_OF - timedelta(hours=6)).timestamp()))
        for key in ("open", "high", "low", "close", "volume"):
            result["indicators"]["quote"][0][key].append(999)
        result["indicators"]["adjclose"][0]["adjclose"].append(999)
        parsed = market_metrics(payload, {**ASSET, "kind": "commodity_future"}, AS_OF)
        self.assertGreater(parsed["excluded_incomplete_sessions"], 0)
        self.assertEqual(parsed["latest_session"], "2026-11-06")

    def test_overnight_prior_completed_same_date_bar_is_retained(self):
        payload = chart_fixture()
        result = payload["chart"]["result"][0]
        result["meta"]["currentTradingPeriod"] = {"regular": {
            "start": int((AS_OF - timedelta(hours=6)).timestamp()),
            "end": int((AS_OF + timedelta(hours=16)).timestamp())}}
        parsed = market_metrics(payload, {**ASSET, "kind": "commodity_future"}, AS_OF - timedelta(hours=4))
        self.assertEqual(parsed["latest_session"], "2026-11-06")

    def test_missing_last_two_weekdays_is_stale(self):
        payload = chart_fixture()
        result = payload["chart"]["result"][0]
        result["timestamp"] = result["timestamp"][:-2]
        for values in result["indicators"]["quote"][0].values():
            del values[-2:]
        del result["indicators"]["adjclose"][0]["adjclose"][-2:]
        with self.assertRaisesRegex(DataError, "stale_or_holiday"):
            market_metrics(payload, ASSET, AS_OF)

    def test_internal_missing_weekday_is_not_assumed_holiday(self):
        payload = chart_fixture()
        result = payload["chart"]["result"][0]
        del result["timestamp"][-2]
        for values in result["indicators"]["quote"][0].values():
            del values[-2]
        del result["indicators"]["adjclose"][0]["adjclose"][-2]
        with self.assertRaisesRegex(DataError, "missing_weekday_or_holiday"):
            market_metrics(payload, ASSET, AS_OF)

    def test_wrong_symbol_rejected(self):
        payload = chart_fixture()
        payload["chart"]["result"][0]["meta"]["symbol"] = "OTHER"
        with self.assertRaisesRegex(DataError, "symbol_mismatch"):
            market_metrics(payload, ASSET, AS_OF)

    def test_commodity_roll_is_explicitly_unverified(self):
        asset = {**ASSET, "kind": "commodity_future"}
        result = market_metrics(chart_fixture(), asset, AS_OF)
        self.assertFalse(result["contract_roll_verified"])
        self.assertEqual(result["return_basis"], "continuous_futures_close")

    def test_news_sums_matches_not_norm(self):
        result = parse_news_count(news_fixture(), AS_OF)
        self.assertEqual(result["news_articles"], 1680)

    def test_news_end_bucket_is_not_counted(self):
        payload = news_fixture()
        payload["timeline"][0]["data"].append({"date": AS_OF.strftime("%Y%m%dT%H%M%SZ"), "value": 999, "norm": 1000})
        result = parse_news_count(payload, AS_OF)
        self.assertEqual(result["news_articles"], 1680)
        self.assertEqual(result["news_intervals"], 168)

    def test_one_hour_internal_gap_is_rejected(self):
        payload = news_fixture()
        del payload["timeline"][0]["data"][40]
        with self.assertRaisesRegex(DataError, "incomplete_news"):
            parse_news_count(payload, AS_OF)

    def test_bounded_trailing_lag_is_explicit(self):
        payload = news_fixture()
        del payload["timeline"][0]["data"][-1]
        result = parse_news_count(payload, AS_OF)
        self.assertFalse(result["news_coverage_complete"])
        self.assertEqual(result["news_missing_trailing_hours"], 1)
        self.assertEqual(result["news_coverage_end_exclusive_utc"], (AS_OF - timedelta(hours=1)).isoformat())

    def test_zero_news_is_valid_only_with_complete_timeline(self):
        self.assertEqual(parse_news_count(news_fixture(0), AS_OF)["news_articles"], 0)
        with self.assertRaises(DataError):
            parse_news_count({"timeline": [{"data": []}]}, AS_OF)

    def test_smoothed_or_truncated_news_rejected(self):
        with self.assertRaisesRegex(DataError, "fractional"):
            parse_news_count(news_fixture(0.5), AS_OF)
        payload = news_fixture()
        payload["timeline"][0]["data"] = payload["timeline"][0]["data"][-5:]
        with self.assertRaisesRegex(DataError, "incomplete_news"):
            parse_news_count(payload, AS_OF)
        payload = news_fixture()
        del payload["timeline"][0]["data"][20:45]
        with self.assertRaisesRegex(DataError, "incomplete_news"):
            parse_news_count(payload, AS_OF)

    def test_retry_bound_three_attempts_and_safe_error(self):
        calls = []
        def fail(request, timeout):
            calls.append(request.full_url)
            raise urllib.error.URLError("sensitive provider payload")
        client = HttpClient(opener=fail, sleeper=lambda delay: None)
        with self.assertRaises(DataError) as caught:
            client.get_json("https://query1.finance.yahoo.com/test", context="market:TEST")
        self.assertEqual(len(calls), 3)
        self.assertNotIn("sensitive", str(caught.exception))
        self.assertEqual(client.failures[0]["attempts"], 3)

    def test_json_get_caches_success(self):
        calls = []
        def get(request, timeout):
            calls.append(1)
            return io.BytesIO(json.dumps({"ok": True}).encode())
        client = HttpClient(opener=get)
        url = "https://query1.finance.yahoo.com/test"
        self.assertEqual(client.get_json(url), {"ok": True})
        client.get_json(url)
        self.assertEqual(len(calls), 1)

    def test_news_url_uses_raw_no_smoothing_and_exact_window(self):
        url = gdelt_url("gold futures", AS_OF)
        self.assertIn("mode=TimelineVolRaw", url)
        self.assertIn("timelinesmooth=0", url)
        self.assertIn("startdatetime=20261031000000", url)

    def test_tied_metrics_have_tied_scores(self):
        rows = [{"symbol": s, "return_pct": 1, "volume_ratio": 2, "news_articles": 10} for s in ["B", "A"]]
        ranked = rank_rows(rows, with_news=True)
        self.assertEqual([r["score"] for r in ranked], [50, 50])
        self.assertEqual(ranked[0]["symbol"], "A")


if __name__ == "__main__":
    unittest.main()
