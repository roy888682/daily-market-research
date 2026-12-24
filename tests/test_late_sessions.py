"""Yahoo blanks the newest daily bar for hours, and US futures skip US holidays."""
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from market_report.data import DataError, market_metrics

# New York is UTC-5 in winter. A fixed zone keeps the tests independent of the
# optional Windows timezone package.
EASTERN = timezone(timedelta(hours=-5))
HOLIDAYS = {date(2026, 11, 26), date(2026, 12, 25)}
KEYS = ("open", "high", "low", "close", "volume")
ETF = {"symbol": "TEST", "name": "ETF", "kind": "industry_etf", "news_query": "test"}
FUTURE = {"symbol": "TEST", "name": "선물", "kind": "commodity_future", "news_query": "test"}


def new_york(day, hour, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=EASTERN)


def chart(last_session, *, exchange="PCX", quote_day=None):
    """Daily bars for every New York session in the 80 days up to last_session."""
    days = [last_session - timedelta(days=offset) for offset in range(80, -1, -1)]
    days = [day for day in days if day.weekday() < 5 and day not in HOLIDAYS]
    closes = [100.0 + i for i in range(len(days))]
    quote = {"open": [c - 1 for c in closes], "high": [c + 1 for c in closes],
             "low": [c - 2 for c in closes], "close": closes[:], "volume": [1000] * len(days)}
    quote_day = quote_day or last_session
    return {"chart": {"error": None, "result": [{
        "meta": {"symbol": "TEST", "exchangeTimezoneName": "America/New_York", "exchangeName": exchange,
                 "currency": "USD", "regularMarketTime": int(new_york(quote_day, 16).timestamp()),
                 "regularMarketPrice": closes[-1], "regularMarketVolume": 3000,
                 "regularMarketDayHigh": closes[-1] + 1, "regularMarketDayLow": closes[-1] - 2},
        "timestamp": [int(new_york(day, 9, 30).timestamp()) for day in days],
        "indicators": {"quote": [quote], "adjclose": [{"adjclose": closes[:]}]}}]}}


def result_of(payload):
    return payload["chart"]["result"][0]


def blank_last_bar(payload):
    result = result_of(payload)
    for key in KEYS:
        result["indicators"]["quote"][0][key][-1] = None
    result["indicators"]["adjclose"][0]["adjclose"][-1] = None


def remove_bar(payload, day):
    result = result_of(payload)
    index = [datetime.fromtimestamp(t, EASTERN).date() for t in result["timestamp"]].index(day)
    for values in (result["timestamp"], result["indicators"]["adjclose"][0]["adjclose"],
                   *result["indicators"]["quote"][0].values()):
        del values[index]


class LateSessionTests(unittest.TestCase):
    # The failed run of 2026-12-24 11:15 KST, which is 21:15 on the 23rd in New York.
    SESSION = date(2026, 12, 23)
    AS_OF = new_york(SESSION, 21, 15)

    def measure(self, payload, asset=ETF, as_of=None):
        with patch("market_report.data.ZoneInfo", return_value=EASTERN):
            return market_metrics(payload, asset, as_of or self.AS_OF)

    def test_blank_newest_bar_uses_the_closing_quote(self):
        complete = self.measure(chart(self.SESSION))
        self.assertEqual(complete["latest_session_source"], "daily_bar")
        for hide in (blank_last_bar, lambda payload: remove_bar(payload, self.SESSION)):
            payload = chart(self.SESSION)
            hide(payload)
            result = self.measure(payload)
            self.assertEqual(result["latest_session"], "2026-12-23")
            self.assertEqual(result["latest_session_source"], "closing_quote")
            for key in ("last_close", "return_pct", "last_session_return_pct", "recent_sessions"):
                self.assertEqual(result[key], complete[key])
            # Four sessions of 1,000 shares and the quote's 3,000.
            self.assertEqual(result["recent_average_volume"], 1400)

    def test_newest_bar_with_a_stray_opening_print_uses_the_closing_quote(self):
        # IGV after the early close of 2026-12-24: open 104.03, low 104.095.
        payload = chart(self.SESSION)
        quote = result_of(payload)["indicators"]["quote"][0]
        quote["open"][-1] = quote["low"][-1] - 0.05
        result = self.measure(payload)
        self.assertEqual(result["latest_session"], "2026-12-23")
        self.assertEqual(result["latest_session_source"], "closing_quote")

    def test_older_bar_is_judged_by_the_prices_that_are_used(self):
        complete = self.measure(chart(self.SESSION))
        payload = chart(self.SESSION)
        quote = result_of(payload)["indicators"]["quote"][0]
        quote["open"][-2] = quote["low"][-2] - 0.05
        self.assertEqual(self.measure(payload)["return_pct"], complete["return_pct"])
        quote["close"][-2] = quote["low"][-2] - 0.05
        with self.assertRaisesRegex(DataError, "invalid_ohlc_order"):
            self.measure(payload)

    def test_quote_from_another_session_is_never_used(self):
        for quote_day in (date(2026, 12, 22), date(2026, 12, 24)):
            payload = chart(self.SESSION, quote_day=quote_day)
            blank_last_bar(payload)
            with self.assertRaisesRegex(DataError, "stale_or_holiday"):
                self.measure(payload)

    def test_incomplete_or_inconsistent_quote_is_never_used(self):
        for change in ({"regularMarketVolume": 0}, {"regularMarketVolume": None}, {"regularMarketPrice": None},
                       {"regularMarketDayHigh": 1}, {"regularMarketDayLow": None}, {"regularMarketTime": None}):
            payload = chart(self.SESSION)
            blank_last_bar(payload)
            result_of(payload)["meta"].update(change)
            with self.subTest(change=change), self.assertRaisesRegex(DataError, "stale_or_holiday"):
                self.measure(payload)

    def test_live_quote_is_not_mistaken_for_a_finished_session(self):
        payload = chart(self.SESSION)
        blank_last_bar(payload)
        # At 11:00 on the 23rd the last finished session is the 22nd.
        result = self.measure(payload, as_of=new_york(self.SESSION, 11))
        self.assertEqual(result["latest_session"], "2026-12-22")
        self.assertEqual(result["latest_session_source"], "daily_bar")

    def test_only_the_newest_session_can_come_from_the_quote(self):
        payload = chart(self.SESSION)
        blank_last_bar(payload)
        remove_bar(payload, date(2026, 12, 22))
        with self.assertRaisesRegex(DataError, "missing_weekday"):
            self.measure(payload)


class FuturesHolidayTests(unittest.TestCase):
    def measure(self, payload, as_of):
        with patch("market_report.data.ZoneInfo", return_value=EASTERN):
            return market_metrics(payload, FUTURE, as_of)

    def test_thanksgiving_and_christmas_weeks_stay_valid(self):
        for last_session, as_of, sessions in (
            (date(2026, 11, 30), new_york(date(2026, 12, 1), 5, 25), 3),   # failed run of 2026-12-01
            (date(2026, 12, 24), new_york(date(2026, 12, 25), 20), 4),     # Christmas night
            (date(2026, 12, 24), new_york(date(2026, 12, 27), 19), 4),     # the following Sunday
            (date(2026, 12, 30), new_york(date(2026, 12, 30), 20), 4),
        ):
            with self.subTest(as_of=as_of.isoformat()):
                payload = chart(last_session, exchange="CMX")
                period = {"start": int(new_york(last_session, 0).timestamp()),
                          "end": int(new_york(last_session, 17).timestamp())}
                result_of(payload)["meta"]["currentTradingPeriod"] = {"regular": period}
                result = self.measure(payload, as_of)
                self.assertEqual(result["latest_session"], last_session.isoformat())
                self.assertEqual(result["recent_sessions"], sessions)

    def test_blank_newest_bar_falls_back_one_session_without_the_overnight_quote(self):
        payload = chart(date(2026, 12, 24), exchange="CMX")
        blank_last_bar(payload)
        # Yahoo's hours for the early close of 2026-12-24.
        result_of(payload)["meta"]["currentTradingPeriod"] = {"regular": {
            "start": int(new_york(date(2026, 12, 24), 9, 30).timestamp()),
            "end": int(new_york(date(2026, 12, 24), 13).timestamp())}}
        result = self.measure(payload, new_york(date(2026, 12, 24), 20))
        self.assertEqual(result["latest_session"], "2026-12-23")
        self.assertEqual(result["latest_session_source"], "daily_bar")
        remove_bar(payload, date(2026, 12, 23))
        with self.assertRaisesRegex(DataError, "stale_or_holiday"):
            self.measure(payload, new_york(date(2026, 12, 24), 20))

    def test_missing_ordinary_day_is_still_rejected(self):
        payload = chart(date(2026, 12, 24), exchange="CMX")
        remove_bar(payload, date(2026, 12, 22))
        with self.assertRaisesRegex(DataError, "missing_weekday"):
            self.measure(payload, new_york(date(2026, 12, 25), 20))


if __name__ == "__main__":
    unittest.main()
