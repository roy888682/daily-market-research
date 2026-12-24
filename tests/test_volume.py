"""Sessions without a recorded volume, and futures that change contract months."""
import json
import unittest
import urllib.error
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

from market_report.data import DataError, HttpClient, contract_symbols, fetch_contract_charts, market_metrics
from market_report.report import build_report
from test_late_sessions import EASTERN, ETF, FUTURE, chart, new_york, result_of

UTC = timezone.utc
SESSION = date(2026, 12, 23)
AS_OF = new_york(SESSION, 21, 15)
SILVER = {**FUTURE, "contract": "SI{month}.CMX"}
CONFIG = Path(__file__).resolve().parents[1] / "config" / "universe.json"


def edit(payload, day, **values):
    """Change one session of a chart; volume=0 is how Yahoo marks an unrecorded one."""
    result = result_of(payload)
    index = [datetime.fromtimestamp(t, EASTERN).date() for t in result["timestamp"]].index(day)
    for key, value in values.items():
        result["indicators"]["quote"][0][key][index] = value
        if key == "close":
            result["indicators"]["adjclose"][0]["adjclose"][index] = value


def closed_chart(exchange):
    """A chart outside the US calendar whose SESSION is over at AS_OF."""
    payload = chart(SESSION, exchange=exchange)
    result_of(payload)["meta"]["currentTradingPeriod"] = {"regular": {
        "start": int(new_york(SESSION, 9, 30).timestamp()), "end": int(new_york(SESSION, 16).timestamp())}}
    return payload


def measure(payload, asset, contracts=None, as_of=AS_OF):
    with patch("market_report.data.ZoneInfo", return_value=EASTERN):
        return market_metrics(payload, asset, as_of, contracts)


class UnrecordedVolumeTests(unittest.TestCase):
    def test_session_without_volume_only_leaves_the_volume_averages(self):
        for asset, exchange in ((FUTURE, "CMX"), (ETF, "PCX")):
            complete = measure(chart(SESSION, exchange=exchange), asset)
            for day in (date(2026, 12, 21), date(2026, 12, 14), date(2026, 11, 24)):
                with self.subTest(kind=asset["kind"], day=day):
                    payload = chart(SESSION, exchange=exchange)
                    edit(payload, day, volume=0)
                    result = measure(payload, asset)
                    for key in ("return_pct", "last_session_return_pct", "volume_ratio", "latest_session",
                                "recent_sessions", "baseline_sessions"):
                        self.assertEqual(result[key], complete[key])
                    self.assertEqual(result["sessions_without_volume"], 1)

    def test_too_few_sessions_with_volume_are_not_enough(self):
        payload = closed_chart("CMX")
        for day in (17, 18, 21):
            edit(payload, date(2026, 12, day), volume=0)
        self.assertEqual(measure(payload, FUTURE)["volume_ratio"], 1)
        edit(payload, date(2026, 12, 22), volume=0)
        with self.assertRaisesRegex(DataError, "zero_volume"):
            measure(payload, FUTURE)

    def test_gap_in_a_longer_baseline_is_still_found(self):
        payload = chart(SESSION)
        edit(payload, date(2026, 12, 14), volume=0)
        self.assertEqual(measure(payload, ETF)["sessions_without_volume"], 1)
        # The baseline now reaches back one more session, to 2026-11-17.
        edit(payload, date(2026, 11, 17), open=None, close=None)
        with self.assertRaisesRegex(DataError, "missing_session_in_volume_baseline"):
            measure(payload, ETF)

    def test_half_day_placeholder_is_replaced_by_the_closing_quote(self):
        # 0700.HK on 2026-12-24: one price of 358.80 without volume, closing quote 359.
        payload = closed_chart("HKG")
        close = result_of(payload)["meta"]["regularMarketPrice"]
        edit(payload, SESSION, open=close - 0.2, high=close - 0.2, low=close - 0.2, close=close - 0.2, volume=0)
        result = measure(payload, {**ETF, "kind": "stock"})
        self.assertEqual(result["last_close"], close)
        self.assertEqual(result["latest_session_source"], "closing_quote")

    def test_placeholder_price_never_enters_a_return(self):
        stock = {**ETF, "kind": "stock"}
        for day, used in ((date(2026, 12, 22), True), (date(2026, 12, 16), True),
                          (date(2026, 12, 18), False), (date(2026, 12, 10), False)):
            with self.subTest(day=day):
                payload = closed_chart("HKG")
                edit(payload, day, open=100, high=100, low=100, close=100, volume=0)
                if used:
                    with self.assertRaisesRegex(DataError, "provisional_price"):
                        measure(payload, stock)
                else:
                    self.assertEqual(measure(payload, stock)["volume_ratio"], 1)

    def test_whole_market_without_volume_still_gives_a_ratio(self):
        # Every future on 2026-04-02, the day before Good Friday.
        payload = chart(date(2026, 4, 7), exchange="CMX")
        edit(payload, date(2026, 4, 2), volume=0)
        for as_of in (new_york(date(2026, 4, 7), 20), new_york(date(2026, 4, 8), 5)):
            self.assertEqual(measure(payload, FUTURE, as_of=as_of)["volume_ratio"], 1)


class ContractMonthTests(unittest.TestCase):
    def test_nearest_delivery_months(self):
        for day, expected in ((date(2026, 12, 25), ["SIZ26.CMX", "SIH27.CMX"]),
                              (date(2027, 1, 5), ["SIH27.CMX", "SIK27.CMX"]),
                              (date(2027, 2, 26), ["SIH27.CMX", "SIK27.CMX"]),
                              (date(2027, 6, 28), ["SIN27.CMX", "SIU27.CMX"]),
                              (date(2027, 10, 1), ["SIZ27.CMX", "SIH28.CMX"])):
            self.assertEqual(contract_symbols(SILVER, datetime(day.year, day.month, day.day, tzinfo=UTC)), expected)
        self.assertEqual(contract_symbols(FUTURE, AS_OF), [])

    def month(self, code, volumes, price_shift=0):
        payload = chart(SESSION, exchange="CMX")
        result = result_of(payload)
        result["meta"]["symbol"] = code
        quote = result["indicators"]["quote"][0]
        quote["volume"][:] = volumes(len(quote["volume"]))
        quote["close"][:] = [close + price_shift for close in quote["close"]]
        return payload

    def test_thin_series_takes_the_busiest_month(self):
        # Silver on 2026-11-27: the listed series jumped from 82 to 48,110
        # contracts and the report showed 109 times the usual volume.
        roll = [48000, 9000, 900, 700, 100]
        listed = self.month("TEST", lambda size: [100] * (size - 5) + roll)
        expiring = self.month("SIZ26.CMX", lambda size: [60000] * (size - 5) + roll)
        active = self.month("SIH27.CMX", lambda size: [5000] * (size - 5) + [60000] * 5, price_shift=50)
        result = measure(listed, SILVER, [expiring, active])
        self.assertEqual(result["volume_ratio"], 1)
        self.assertEqual(result["sessions_without_volume"], 0)
        self.assertEqual(result["contract"], "SIH27.CMX")
        self.assertTrue(result["source_url"].endswith("/SIH27.CMX/history/"))
        self.assertGreater(measure(listed, FUTURE)["volume_ratio"], 100)

    def test_return_compares_one_contract_month(self):
        # Copper on 2026-12-24: the newest price came from March while the older
        # ones were December's, so +0.6% would have been reported as +1.9%.
        listed = self.month("TEST", lambda size: [500] * size)
        closes = result_of(listed)["indicators"]["quote"][0]
        active = self.month("SIH27.CMX", lambda size: [60000] * size, price_shift=3)
        for key in ("open", "high", "low", "close"):
            closes[key][-2] += 3
        result = measure(listed, SILVER, [active])
        march = result_of(active)["indicators"]["quote"][0]["close"]
        self.assertAlmostEqual(result["return_pct"], (march[-2] / march[-6] - 1) * 100)
        self.assertEqual(result["last_close"], march[-2])
        self.assertTrue(result["contract_roll_verified"])
        march[-6] = None
        with self.assertRaisesRegex(DataError, "provisional_price"):
            measure(listed, SILVER, [active])

    def test_series_keeps_the_volume_of_an_expired_month(self):
        listed = self.month("TEST", lambda size: [2000] * (size - 15) + [3] * 10 + [2000] * 5)
        active = self.month("ZCH27.CBT", lambda size: [500] * (size - 15) + [2000] * 15)
        self.assertEqual(measure(listed, SILVER, [active])["volume_ratio"], 1)

    def test_missing_or_broken_contract_charts_exclude_the_asset(self):
        broken = chart(SESSION, exchange="CMX")
        del result_of(broken)["indicators"]["quote"][0]["volume"][-1]
        for charts, code in ((None, "contract_month_unavailable"), ([], "contract_month_unavailable"),
                             ([broken], "invalid_contract_chart"),
                             ([{"chart": {"result": None}}], "invalid_contract_chart")):
            with self.subTest(code=code), self.assertRaisesRegex(DataError, code):
                measure(chart(SESSION, exchange="CMX"), SILVER, charts)

    def test_only_an_expired_contract_may_be_missing(self):
        def client(codes):
            def opener(request, timeout):
                raise urllib.error.HTTPError(request.full_url, codes["Z26" in request.full_url], "", {}, None)
            return HttpClient(opener=opener, sleeper=lambda seconds: None)
        self.assertEqual(fetch_contract_charts(client({True: 404, False: 404}), SILVER, AS_OF), [])
        with self.assertRaisesRegex(DataError, "SIH27.CMX: http_500"):
            fetch_contract_charts(client({True: 404, False: 500}), SILVER, AS_OF)

    def test_configured_contracts_reach_the_report(self):
        universe = json.loads(CONFIG.read_text(encoding="utf-8"))
        self.assertEqual({asset["symbol"] for asset in universe["commodities"] if "contract" in asset},
                         {"SI=F", "HG=F", "ZC=F", "ZW=F"})

        class Client:
            failures = []

            def get_json(self, url, *, context):
                raise DataError(context + ": http_404 after 3 attempts")

        with self.assertRaises(Exception) as caught:
            build_report(CONFIG, AS_OF, client=Client())
        self.assertIn("은·구리·옥수수·밀 선물은 연속선물 대신", caught.exception.report["methodology"]["contract"])


if __name__ == "__main__":
    unittest.main()
