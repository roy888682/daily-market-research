"""Measure global equity sectors against the same USD market benchmark."""
import re
from concurrent.futures import ThreadPoolExecutor, as_completed

from .data import DataError, google_news_url, market_metrics, parse_google_news_rss, yahoo_url

SECTOR_FUND_SOURCE = "https://www.ishares.com/us/literature/presentation/ishares-sector-and-industry-etfs.pdf"
ALERT_THRESHOLDS = {"week_return_pct": 3.0, "relative_pp": 2.0, "volume_ratio": 1.5}
_PICKS_HEADLINE = re.compile(
    r"\b(?:stocks?|shares?|etfs?) (?:worth watching|to (?:buy|watch|research|consider|own))\b",
    re.IGNORECASE,
)


def _market_row(client, asset, as_of):
    symbol = asset["symbol"]
    payload = client.get_json(yahoo_url(symbol), context=f"sector_market:{symbol}")
    metrics = market_metrics(payload, {"kind": "sector_etf", "news_query": "", **asset}, as_of)
    if (metrics["currency"], metrics["return_basis"]) != ("USD", "adjusted_close"):
        raise DataError("sector_return_basis_unverified")
    return {**metrics, "status": "validated"}


def _alert_reasons(row):
    week = row["return_pct"]
    relative = row["relative_pp"]
    volume = row["volume_ratio"]
    reasons = []
    if abs(week) >= ALERT_THRESHOLDS["week_return_pct"]:
        reasons.append(f"주간 {'급등' if week > 0 else '급락'} {week:+.2f}%")
    if relative is not None and abs(relative) >= ALERT_THRESHOLDS["relative_pp"]:
        reasons.append(f"ACWI {'상회' if relative > 0 else '하회'} {abs(relative):.2f}%p")
    if volume >= ALERT_THRESHOLDS["volume_ratio"]:
        reasons.append(f"거래량 {volume:.2f}배 · 일평균 {row['recent_average_volume']:,.0f}주")
    return reasons


def _same_window(row, benchmark):
    keys = ("anchor_session", "latest_session", "recent_sessions", "currency", "return_basis")
    return benchmark["status"] == "validated" and all(row[key] == benchmark[key] for key in keys)


def _relevant_headlines(sample, terms):
    return [
        item for item in sample["news_evidence"]
        if item["title"] and item["link"]
        and not _PICKS_HEADLINE.search(item["title"])
        and any(re.search(r"\b" + re.escape(term), item["title"], re.IGNORECASE) for term in terms)
    ][:3]


def collect_stock_sectors(config, as_of, client, progress):
    sectors = config["items"]
    rows = {asset["symbol"]: {"symbol": asset["symbol"], "name": asset["name"], "status": "unavailable"}
            for asset in [*sectors, config["benchmark"]]}

    def note_failed_request(context, symbol, stage):
        if any(failure["context"] == context for failure in getattr(client, "failures", [])):
            progress("api_failure", {"category": "stock_sectors", "symbol": symbol,
                "stage": stage, "status": "failed_after_retries"})

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(_market_row, client, asset, as_of): asset["symbol"]
                   for asset in [*sectors, config["benchmark"]]}
        for future in as_completed(futures):
            symbol = futures[future]
            try:
                rows[symbol].update(future.result())
            except (DataError, ValueError, OverflowError):
                rows[symbol]["reason"] = "price_or_volume_unverified"
                note_failed_request(f"sector_market:{symbol}", symbol, "market")

    benchmark = rows[config["benchmark"]["symbol"]]
    sector_rows = [rows[asset["symbol"]] for asset in sectors]
    checked = [row for row in sector_rows if row["status"] == "validated"]
    for row in checked:
        row["relative_pp"] = (row["return_pct"] - benchmark["return_pct"]
                              if _same_window(row, benchmark) else None)
        row["alert_reasons"] = _alert_reasons(row)

    def fetch_headlines(asset):
        url = google_news_url(asset["news_query"])
        sample = parse_google_news_rss(client.get_xml(url, context=f"sector_news:{asset['symbol']}"), as_of,
                                       evidence_limit=100)
        return {
            "news_source_url": url,
            "news_articles": sample["news_articles"],
            "news_capped": sample["news_capped"],
            "news_evidence": _relevant_headlines(sample, asset["headline_terms"]),
            "news_status": "checked",
        }

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(fetch_headlines, asset): asset["symbol"] for asset in sectors}
        for future in as_completed(futures):
            symbol = futures[future]
            try:
                rows[symbol].update(future.result())
            except (DataError, ValueError, OverflowError):
                rows[symbol]["news_status"] = "unavailable"
                note_failed_request(f"sector_news:{symbol}", symbol, "news")

    checked.sort(key=lambda row: (-row["return_pct"], row["symbol"]))
    comparable = [row for row in checked if row["relative_pp"] is not None]
    return {
        "benchmark": benchmark,
        "rows": [*checked, *(row for row in sector_rows if row["status"] != "validated")],
        "verified_count": len(checked),
        "total_count": len(sector_rows),
        "advancing_count": sum(row["return_pct"] > 0 for row in checked),
        "comparable_count": len(comparable),
        "outperforming_count": sum(row["relative_pp"] > 0 for row in comparable),
        "alert_count": sum(bool(row["alert_reasons"]) for row in checked),
        "alert_thresholds": ALERT_THRESHOLDS,
        "fund_source_url": SECTOR_FUND_SOURCE,
        "news_provider": "google_news_rss",
    }
