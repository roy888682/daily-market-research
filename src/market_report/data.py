"""Free public-data adapters. These feeds have no real-time or uptime guarantee."""
from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .us_sessions import COVERED_YEARS, US_EQUITY_EXCHANGES, is_session_day, previous_session_day, published_close_hour

UTC = timezone.utc


class DataError(RuntimeError):
    """A fetch or validation failed; messages contain no provider payload."""


class HttpClient:
    """Bounded public JSON/XML GETs with at most three attempts and caching."""

    def __init__(self, *, opener=None, sleeper=time.sleep, clock=time.monotonic,
                 timeout=25, news_interval=6.0):
        self.opener = opener or urllib.request.urlopen
        self.sleeper = sleeper
        self.clock = clock
        self.timeout = timeout
        self.news_interval = news_interval
        self._last_news_request = None
        self._cache = {}
        self.failures = []

    def get_json(self, url: str, *, context: str = "data"):
        def decode(raw):
            result = json.loads(raw.decode("utf-8-sig"))
            if not isinstance(result, (dict, list)):
                raise DataError("invalid_json_root")
            return result
        return self._get_decoded(url, context=context, decoder=decode, accept="application/json")

    def get_xml(self, url: str, *, context: str = "news"):
        return self._get_decoded(url, context=context, decoder=ET.fromstring,
                                 accept="application/rss+xml,application/xml,text/xml")

    def _get_decoded(self, url, *, context, decoder, accept):
        if url in self._cache:
            return self._cache[url]
        host = urllib.parse.urlsplit(url).hostname
        if host not in {"query1.finance.yahoo.com", "api.gdeltproject.org", "news.google.com"}:
            raise DataError("Unapproved public-data host")
        last_reason = "request_failed"
        for attempt in range(3):
            if host == "api.gdeltproject.org":
                now = self.clock()
                if self._last_news_request is not None:
                    delay = self.news_interval - (now - self._last_news_request)
                    if delay > 0:
                        self.sleeper(delay)
                self._last_news_request = self.clock()
            request = urllib.request.Request(url, headers={
                "User-Agent": "Mozilla/5.0 (compatible; DailyMarketResearch/1.0)",
                "Accept": accept,
            })
            try:
                with self.opener(request, timeout=self.timeout) as response:
                    raw = response.read(8_000_001)
                    if len(raw) > 8_000_000:
                        raise DataError("response_too_large")
                    result = decoder(raw)
                self._cache[url] = result
                return result
            except urllib.error.HTTPError as exc:
                last_reason = f"http_{exc.code}"
            except (urllib.error.URLError, TimeoutError, OSError):
                last_reason = "network_error"
            except (ValueError, UnicodeError, ET.ParseError, DataError):
                last_reason = "invalid_response"
            if attempt < 2:
                self.sleeper(2 ** attempt)
        failure = {"context": context, "reason": last_reason, "attempts": 3}
        self.failures.append(failure)
        raise DataError(f"{context}: {last_reason} after 3 attempts")


def google_news_url(query: str) -> str:
    return "https://news.google.com/rss/search?" + urllib.parse.urlencode({
        "q": f"{query} when:7d", "hl": "en-US", "gl": "US", "ceid": "US:en"})


def _canonical_article_link(link: str) -> str:
    try:
        parts = urllib.parse.urlsplit(link.strip())
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            return ""
        query = [(key, value) for key, value in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
                 if not key.lower().startswith("utm_") and key.lower() not in {"gclid", "fbclid", "oc"}]
        return urllib.parse.urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path,
                                       urllib.parse.urlencode(sorted(query)), ""))
    except ValueError:
        return ""


def parse_google_news_rss(payload, as_of: datetime, *, evidence_limit: int = 3) -> dict:
    """Count dated, unique sampled RSS articles; never claim exhaustive news."""
    if as_of.tzinfo is None:
        raise DataError("as_of must be timezone-aware")
    if isinstance(payload, (bytes, str)):
        try:
            payload = ET.fromstring(payload)
        except ET.ParseError:
            raise DataError("invalid_rss_xml") from None
    if not isinstance(payload, ET.Element) or payload.tag != "rss" or payload.find("channel") is None:
        raise DataError("invalid_rss_schema")
    items = payload.findall("./channel/item")
    start, end = as_of.astimezone(UTC) - timedelta(days=7), as_of.astimezone(UTC)
    seen = set()
    seen_links = set()
    seen_guids = set()
    evidence = []
    invalid_dates = old = future = duplicates = missing_identity = 0
    valid_dates = 0
    article_dates = []
    for item in items:
        published = (item.findtext("pubDate") or "").strip()
        try:
            stamp = parsedate_to_datetime(published)
            if stamp.tzinfo is None or stamp.utcoffset() is None:
                raise ValueError("date lacks timezone")
            stamp = stamp.astimezone(UTC)
        except (TypeError, ValueError, OverflowError):
            invalid_dates += 1
            continue
        valid_dates += 1
        if stamp < start:
            old += 1
            continue
        if stamp >= end:
            future += 1
            continue
        guid = (item.findtext("guid") or "").strip()
        link = _canonical_article_link(item.findtext("link") or "")
        identity = "guid:" + guid if guid else ("link:" + link if link else "")
        if not identity:
            missing_identity += 1
            continue
        if identity in seen or (guid and guid in seen_guids) or (link and link in seen_links):
            duplicates += 1
            continue
        seen.add(identity)
        if guid:
            seen_guids.add(guid)
        if link:
            seen_links.add(link)
        article_dates.append(stamp)
        evidence.append({"title": (item.findtext("title") or "").strip(), "link": link,
                         "guid": guid, "published_at_utc": stamp.isoformat(),
                         "publisher": (item.findtext("source") or "").strip()})
    if items and valid_dates == 0:
        raise DataError("rss_has_no_valid_publication_dates")
    if items and len(items) == missing_identity + invalid_dates:
        raise DataError("rss_has_no_identifiable_dated_articles")
    evidence.sort(key=lambda row: row["published_at_utc"], reverse=True)
    return {
        "news_articles": len(seen), "news_provider": "google_news_rss", "news_cap": 100,
        "news_capped": len(items) >= 100, "news_sampled": True,
        "news_count_definition": "Google News RSS 검색에서 수집한 최근7일 고유 기사수; 전체언급량 아님",
        "news_window_start_utc": start.isoformat(), "news_window_end_utc": end.isoformat(),
        "news_sampling_period_start_inclusive_utc": start.isoformat(),
        "news_sampling_period_end_exclusive_utc": end.isoformat(),
        "news_total_feed_items": len(items), "news_duplicate_items": duplicates,
        "news_invalid_date_items": invalid_dates, "news_old_items": old,
        "news_future_or_end_boundary_items": future, "news_missing_identity_items": missing_identity,
        "news_earliest_collected_article_utc": min(article_dates).isoformat() if article_dates else None,
        "news_latest_collected_article_utc": max(article_dates).isoformat() if article_dates else None,
        "news_evidence": evidence[:evidence_limit], "news_exhaustive_coverage": False,
    }


def _number(value, name: str, *, allow_zero=False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DataError(f"{name}: missing/non-numeric")
    if not math.isfinite(value) or (value < 0 if allow_zero else value <= 0):
        raise DataError(f"{name}: invalid value")
    return float(value)


def yahoo_url(symbol: str) -> str:
    return ("https://query1.finance.yahoo.com/v8/finance/chart/"
            + urllib.parse.quote(symbol, safe="")
            + "?range=3mo&interval=1d&events=div%2Csplits")


# Silver, copper, corn and wheat trade in these delivery months.
_DELIVERY_MONTHS = {3: "H", 5: "K", 7: "N", 9: "U", 12: "Z"}


def contract_symbols(asset: dict, as_of: datetime) -> list[str]:
    """The two nearest delivery months. One of them carries most of the trading."""
    template = asset.get("contract")
    if not template:
        return []
    first = as_of.year * 12 + as_of.month - 1
    codes = [f"{_DELIVERY_MONTHS[n % 12 + 1]}{n // 12 % 100:02d}"
             for n in range(first, first + 7) if n % 12 + 1 in _DELIVERY_MONTHS]
    return [template.format(month=code) for code in codes[:2]]


def fetch_contract_charts(client, asset: dict, as_of: datetime) -> list[dict]:
    charts = []
    for symbol in contract_symbols(asset, as_of):
        try:
            charts.append(client.get_json(yahoo_url(symbol), context=f"contract:{symbol}"))
        except DataError as error:
            # Yahoo drops a contract once it expires. Any other failure could
            # hide the busiest month, so the asset is excluded instead.
            if "http_404" not in str(error):
                raise
    return charts


def _use_busiest_contract(bars: list[dict], charts: list[dict], exchange_zone) -> str:
    """Measure a futures series by the contract month that trades most.

    Yahoo's continuous silver, copper, corn and wheat follow a contract about to
    expire, so their volume jumps and their newest price can come from another
    month. The listed volume still stands in for months that have expired since.
    """
    months = {}
    try:
        for chart in charts:
            result = chart["chart"]["result"][0]
            quote = result["indicators"]["quote"][0]
            sessions = months[result["meta"]["symbol"]] = {}
            for stamp, close, volume in zip(result["timestamp"], quote["close"], quote["volume"], strict=True):
                if close is not None:
                    day = datetime.fromtimestamp(stamp, UTC).astimezone(exchange_zone).date()
                    sessions[day] = _number(close, "close"), _number(volume or 0, "volume", allow_zero=True)
    except (KeyError, TypeError, IndexError, ValueError):
        raise DataError("invalid_contract_chart") from None
    if not months:
        raise DataError("contract_month_unavailable")

    def volume_on(symbol, day):
        return months[symbol].get(day, (None, 0))[1]

    busiest = max(months, key=lambda symbol: sum(volume_on(symbol, bar["date"]) for bar in bars[-5:]))
    for bar in bars:
        day = bar["date"]
        bar["volume"] = max(bar["volume"], *(volume_on(symbol, day) for symbol in months))
        bar["provisional"] = day not in months[busiest]
        if not bar["provisional"]:
            bar["close"] = bar["return_close"] = months[busiest][day][0]
    return busiest


def _expected_latest_session(meta: dict, local_now: datetime, *, us_equity: bool, us_calendar: bool):
    """Use published US equity hours or the provider's regular close.

    Use the provider's regular-session close wall time in the exchange's
    timezone. For overnight futures this also recognizes the completed session
    preceding an already-open next session on the same calendar date.
    """
    day = local_now.date()
    if not is_session_day(day, us_calendar):
        return previous_session_day(day, us_calendar)
    close_hour = published_close_hour(day) if us_equity else None
    if close_hour is not None:
        cutoff = local_now.replace(hour=close_hour, minute=15, second=0, microsecond=0)
        return day if local_now >= cutoff else previous_session_day(day, us_calendar)
    end = meta.get("currentTradingPeriod", {}).get("regular", {}).get("end")
    if isinstance(end, (int, float)) and not isinstance(end, bool):
        end_local = datetime.fromtimestamp(end, UTC).astimezone(local_now.tzinfo)
        cutoff = local_now.replace(hour=end_local.hour, minute=end_local.minute,
                                   second=end_local.second, microsecond=0) + timedelta(minutes=15)
        if local_now >= cutoff:
            return day
    return previous_session_day(day, us_calendar)


def _bar_from_closing_quote(meta: dict, session, exchange_zone):
    """Rebuild a finished session from the quote sent along with the chart.

    Yahoo leaves the newest daily bar blank for hours after the close, while the
    quote in the same response already holds that session's close and volume.
    """
    try:
        stamp = _number(meta.get("regularMarketTime"), "quote_time")
        close, volume, low, high = [_number(meta.get("regularMarket" + key), "quote")
                                    for key in ("Price", "Volume", "DayLow", "DayHigh")]
    except DataError:
        return None
    if datetime.fromtimestamp(stamp, UTC).astimezone(exchange_zone).date() != session or not low <= close <= high:
        return None
    return {"date": session, "close": close, "return_close": close, "volume": volume, "provisional": False}


def market_metrics(payload: dict, asset: dict, as_of: datetime, contract_charts: list[dict] | None = None) -> dict:
    """Use completed daily bars only. All dates refer to the exchange timezone."""
    if as_of.tzinfo is None:
        raise DataError("as_of must be timezone-aware")
    try:
        chart = payload["chart"]
        if chart.get("error") or len(chart["result"]) != 1:
            raise DataError("provider_chart_error")
        result = chart["result"][0]
        meta = result["meta"]
        if meta["symbol"].upper() != asset["symbol"].upper():
            raise DataError("symbol_mismatch")
        exchange_zone = UTC if meta["exchangeTimezoneName"] in {"UTC", "Etc/UTC"} else ZoneInfo(meta["exchangeTimezoneName"])
        timestamps = result["timestamp"]
        quote = result["indicators"]["quote"][0]
        adjusted = result["indicators"].get("adjclose", [{}])[0].get("adjclose")
        keys = ("open", "high", "low", "close", "volume")
        if not timestamps or any(len(quote[k]) != len(timestamps) for k in keys):
            raise DataError("mismatched_bar_arrays")
        if adjusted is not None and len(adjusted) != len(timestamps):
            raise DataError("mismatched_adjusted_array")
    except (KeyError, TypeError, IndexError, ZoneInfoNotFoundError) as exc:
        raise DataError("invalid_chart_schema") from None
    local_now = as_of.astimezone(exchange_zone)
    boundary = local_now.date() - timedelta(days=7)
    is_future = asset["kind"] == "commodity_future"
    us_equity = (not is_future
                 and meta["exchangeTimezoneName"] == "America/New_York"
                 and meta.get("exchangeName") in US_EQUITY_EXCHANGES)
    # The listed futures trade on CME Group markets, which have no daily bar on
    # US equity holidays.
    us_calendar = us_equity or is_future
    expected_latest = _expected_latest_session(meta, local_now, us_equity=us_equity, us_calendar=us_calendar)
    regular = meta.get("currentTradingPeriod", {}).get("regular", {})
    current_start = regular.get("start")
    current_end = regular.get("end")
    bars = []
    seen_dates = set()
    excluded_incomplete = 0
    for i, stamp in enumerate(timestamps):
        if isinstance(stamp, bool) or not isinstance(stamp, (float, int)):
            raise DataError("invalid_bar_timestamp")
        local_bar = datetime.fromtimestamp(stamp, UTC).astimezone(exchange_zone)
        day = local_bar.date()
        # Futures sessions can open the previous calendar day. Exclude the
        # current session by its actual trading-period bounds before using a
        # calendar-date check.
        if not us_equity and current_start is not None and current_end is not None and stamp >= current_start and as_of.timestamp() < current_end + 900:
            excluded_incomplete += 1
            continue
        if day > local_now.date():
            raise DataError("future_bar")
        if us_equity:
            if day > expected_latest or not is_session_day(day, True):
                excluded_incomplete += 1
                continue
        elif day == local_now.date():
            # A same-day bar is accepted only after the provider's session end,
            # with a 15-minute settlement buffer. Missing session timing is not
            # permission to include an unfinished bar.
            overnight_prior_bar = (asset["kind"] == "commodity_future"
                and current_start is not None and current_end is not None
                and stamp < current_start <= as_of.timestamp()
                and datetime.fromtimestamp(current_end, UTC).astimezone(exchange_zone).date()
                    > datetime.fromtimestamp(current_start, UTC).astimezone(exchange_zone).date())
            if not overnight_prior_bar and (not current_end or as_of.timestamp() < current_end + 900):
                excluded_incomplete += 1
                continue
        if day in seen_dates:
            raise DataError("duplicate_daily_bar")
        seen_dates.add(day)
        values = {k: quote[k][i] for k in keys}
        # Null bars are common on holidays. They are excluded, never filled.
        if any(v is None for v in values.values()):
            continue
        o, h, low, close = [_number(values[k], k) for k in keys[:4]]
        volume = _number(values["volume"], "volume", allow_zero=True)
        if not low <= close <= h:
            raise DataError("invalid_ohlc_order")
        if not low <= o <= h and day == expected_latest and not is_future:
            # Right after the close the opening print can still sit outside the
            # day's range. The closing quote below replaces this unsettled bar.
            continue
        return_close = close
        if asset["kind"] != "commodity_future" and adjusted is not None:
            return_close = _number(adjusted[i], "adjusted_close")
        # Hong Kong half days arrive with no volume and one provisional price.
        # Futures still settle on a day without trades.
        bars.append({"date": day, "close": close, "return_close": return_close, "volume": volume,
                     "provisional": not volume and h == low and not is_future})
    latest_session_source = "daily_bar"
    newest = next((bar for bar in bars if bar["date"] == expected_latest), None)
    # A futures quote keeps moving overnight, so it may already belong to the
    # next session. Only stocks and ETFs have a quote that stops at the close.
    if not is_future and (newest is None or not newest["volume"]):
        closing_bar = _bar_from_closing_quote(meta, expected_latest, exchange_zone)
        if closing_bar:
            bars = [bar for bar in bars if bar is not newest] + [closing_bar]
            latest_session_source = "closing_quote"
    if is_future and newest is None:
        # Futures trade almost around the clock and a run can come before the
        # newest bar. The session before it is then the latest finished one.
        expected_latest = previous_session_day(expected_latest, True)
    bars.sort(key=lambda row: row["date"])
    contract = _use_busiest_contract(bars, contract_charts or [], exchange_zone) if asset.get("contract") else None
    before = [bar for bar in bars if bar["date"] <= boundary]
    recent = [bar for bar in bars if bar["date"] > boundary]
    if len(before) < 20 or len(recent) < 3:
        raise DataError("insufficient_completed_sessions")
    if bars[-1]["date"] < expected_latest:
        raise DataError("stale_or_holiday_market_data")
    # Missing sessions cannot be replaced with estimates. Outside the published
    # US calendar, validation conservatively expects weekdays.
    observed_dates = {bar["date"] for bar in recent}
    expected_day = boundary + timedelta(days=1)
    while expected_day <= expected_latest:
        if is_session_day(expected_day, us_calendar) and expected_day not in observed_dates:
            raise DataError("missing_weekday_or_holiday_in_market_window")
        expected_day += timedelta(days=1)
    if any(bar["provisional"] for bar in (before[-1], *recent[-2:])):
        raise DataError("provisional_price_in_return")
    # Yahoo sometimes records no volume for a session that did trade. Such a
    # session still counts for prices but is left out of both volume averages.
    baseline = [bar for bar in before if bar["volume"]][-20:]
    measured = [bar for bar in recent if bar["volume"]]
    if len(baseline) < 20 or len(measured) < 2:
        raise DataError("zero_volume_in_comparison_window")
    baseline_start = baseline[0]["date"]
    if us_equity and boundary.year in COVERED_YEARS:
        expected_anchor = boundary if is_session_day(boundary, True) else previous_session_day(boundary, True)
        for bar in reversed([bar for bar in before if bar["date"] >= baseline_start]):
            if expected_anchor.year in COVERED_YEARS and bar["date"] != expected_anchor:
                raise DataError("missing_session_in_volume_baseline")
            expected_anchor = previous_session_day(expected_anchor, True)
    for split in result.get("events", {}).get("splits", {}).values():
        split_day = datetime.fromtimestamp(split["date"], UTC).astimezone(exchange_zone).date()
        if baseline_start <= split_day <= recent[-1]["date"]:
            raise DataError("split_distorts_volume_comparison")
    base_volume = sum(bar["volume"] for bar in baseline) / 20
    recent_volume = sum(bar["volume"] for bar in measured) / len(measured)
    return {
        "symbol": asset["symbol"], "name": asset["name"], "kind": asset["kind"],
        "return_pct": (recent[-1]["return_close"] / before[-1]["return_close"] - 1) * 100,
        "last_session_return_pct": (recent[-1]["return_close"] / recent[-2]["return_close"] - 1) * 100,
        "volume_ratio": recent_volume / base_volume,
        "recent_average_volume": recent_volume, "baseline_average_volume": base_volume,
        "recent_sessions": len(recent), "baseline_sessions": 20,
        "sessions_without_volume": sum(not bar["volume"] for bar in bars if bar["date"] >= baseline_start),
        "anchor_session": before[-1]["date"].isoformat(),
        "latest_session": recent[-1]["date"].isoformat(),
        "latest_session_source": latest_session_source,
        "last_close": recent[-1]["close"], "currency": meta.get("currency", "unknown"),
        "exchange_timezone": meta["exchangeTimezoneName"],
        "exchange": meta.get("exchangeName", "unknown"),
        "freshness_expected_latest_weekday": expected_latest.isoformat(),
        "freshness_method": ("conservative_weekday_check_not_exchange_holiday_calendar"
                             if not us_calendar or local_now.year not in COVERED_YEARS
                             else "published_us_equity_calendar" if us_equity
                             else "us_holiday_calendar_for_futures"),
        "return_basis": "single_contract_close" if contract else "continuous_futures_close" if is_future else
            ("adjusted_close" if adjusted is not None else "unadjusted_close"),
        "excluded_incomplete_sessions": excluded_incomplete,
        "contract": contract, "contract_roll_verified": bool(contract) if is_future else None,
        "news_query": asset["news_query"],
        "source_url": "https://finance.yahoo.com/quote/" + urllib.parse.quote(contract or asset["symbol"], safe="") + "/history/",
        "as_of_utc": as_of.astimezone(UTC).isoformat(),
        "retrieved_at_utc": datetime.now(UTC).isoformat(),
    }


def gdelt_url(query: str, as_of: datetime) -> str:
    end = as_of.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    start = end - timedelta(days=7)
    params = {"query": query, "mode": "TimelineVolRaw", "format": "json",
              "startdatetime": start.strftime("%Y%m%d%H%M%S"),
              "enddatetime": end.strftime("%Y%m%d%H%M%S"), "timelinesmooth": "0"}
    return "https://api.gdeltproject.org/api/v2/doc/doc?" + urllib.parse.urlencode(params)


def parse_news_count(payload: dict, as_of: datetime) -> dict:
    try:
        timelines = payload["timeline"]
        if len(timelines) != 1 or not timelines[0]["data"]:
            raise DataError("empty_or_ambiguous_news_timeline")
        points = timelines[0]["data"]
    except (KeyError, TypeError, IndexError):
        raise DataError("invalid_news_schema") from None
    end = as_of.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    start = end - timedelta(days=7)
    seen = set()
    total = 0
    dates = []
    interval_counts = {}
    for point in points:
        try:
            stamp = datetime.strptime(point["date"], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
            value = _number(point["value"], "article_count", allow_zero=True)
            if not value.is_integer():
                raise DataError("smoothed_or_fractional_news_count")
            if "norm" in point and value > _number(point["norm"], "news_norm", allow_zero=True):
                raise DataError("news_count_exceeds_monitored_total")
        except (KeyError, TypeError, ValueError):
            raise DataError("invalid_news_point") from None
        if stamp in seen or stamp < start or stamp > end:
            raise DataError("invalid_news_timeline_dates")
        seen.add(stamp)
        # Some API modes may include a bucket beginning at the requested end.
        # It belongs to the next window and is never counted in [start, end).
        if stamp == end:
            continue
        dates.append(stamp)
        interval_counts[stamp.isoformat()] = int(value)
        total += int(value)
    if not dates:
        raise DataError("empty_news_window")
    dates.sort()
    gaps = [(right - left).total_seconds() for left, right in zip(dates, dates[1:])]
    # DOC API uses hourly buckets for a seven-day window. No leading or
    # internal gap is allowed. One trailing hour of indexing lag is bounded
    # explicitly and exposed to the caller rather than claiming a full week.
    if (min(dates) != start
            or max(dates) < end - timedelta(hours=2)
            or any(gap != 3600 for gap in gaps)):
        raise DataError("incomplete_news_window")
    coverage_end = min(end, max(dates) + timedelta(hours=1))
    missing_trailing_hours = int((end - coverage_end).total_seconds() / 3600)
    return {"news_articles": total, "news_provider": "gdelt", "news_window_start_utc": start.isoformat(),
            "news_window_end_utc": end.isoformat(), "news_first_interval_utc": min(dates).isoformat(),
            "news_last_interval_utc": max(dates).isoformat(), "news_intervals": len(dates),
            "news_coverage_end_exclusive_utc": coverage_end.isoformat(),
            "news_missing_trailing_hours": missing_trailing_hours,
            "news_coverage_complete": missing_trailing_hours == 0,
            "news_interval_counts": interval_counts,
            "news_count_definition": "GDELT가 수집한 기사 중 검색어에 일치하는 기사 수; 전체 인터넷 언급량 아님"}


def percentile_scores(rows: list[dict], key: str) -> dict[str, float]:
    """Average ranks for ties; highest metric gets the highest 0..100 score."""
    values = sorted(row[key] for row in rows)
    if len(values) < 2:
        return {row["symbol"]: 50.0 for row in rows}
    return {row["symbol"]: 100 * (sum(v < row[key] for v in values)
            + (sum(v == row[key] for v in values) - 1) / 2) / (len(values) - 1)
            for row in rows}


def rank_rows(rows: list[dict], *, with_news: bool) -> list[dict]:
    keys = ["return_pct", "volume_ratio"] + (["news_articles"] if with_news else [])
    scores = [percentile_scores(rows, key) for key in keys]
    result = []
    for row in rows:
        item = dict(row)
        item["score" if with_news else "screen_score"] = sum(s[row["symbol"]] for s in scores) / len(keys)
        result.append(item)
    field = "score" if with_news else "screen_score"
    return sorted(result, key=lambda row: (-row[field], row["symbol"]))
