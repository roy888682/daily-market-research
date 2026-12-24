"""Validated, source-labelled Korean market reports. No investment advice."""
from __future__ import annotations

import html
import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .data import (DataError, HttpClient, fetch_contract_charts, gdelt_url, google_news_url, market_metrics,
                   parse_google_news_rss, parse_news_count, rank_rows, yahoo_url)
from .sectors import collect_stock_sectors
from .sector_view import render_sector_html, render_sector_markdown

UTC = timezone.utc
CATEGORY_LABELS = {"commodities": "원자재 선물", "stocks": "글로벌 주식 관찰 목록", "industries": "산업 분야 · ETF 대리 지표"}


class ReportValidationError(RuntimeError):
    def __init__(self, message: str, report: dict):
        super().__init__(message)
        self.report = report


def build_report(universe_path: Path, as_of: datetime | None = None, *,
                 client: HttpClient | None = None, shortlist_size: int = 5,
                 progress=None, news_provider: str | None = None) -> dict:
    """Return a validated report, or raise with a non-sendable partial report.

    progress(stage, details) receives collection progress and API-exhaustion
    events. Callers may persist it and send failure notifications immediately.
    """
    as_of = as_of or datetime.now(UTC)
    if as_of.tzinfo is None:
        raise ValueError("as_of must be timezone-aware")
    if shortlist_size < 3:
        raise ValueError("shortlist_size must be at least 3")
    news_provider = news_provider or os.environ.get("NEWS_PROVIDER", "google_news_rss")
    if news_provider not in {"google_news_rss", "gdelt"}:
        raise ValueError("NEWS_PROVIDER must be google_news_rss or gdelt")
    is_rss = news_provider == "google_news_rss"
    client = client or HttpClient()
    progress = progress or (lambda stage, details: None)
    universe = json.loads(Path(universe_path).read_text(encoding="utf-8"))
    contract_names = "·".join(asset["name"].removesuffix(" 선물")
                              for asset in universe["commodities"] if asset.get("contract"))
    report = {
        "status": "collecting", "generated_at_utc": as_of.astimezone(UTC).isoformat(),
        "generated_at_kst": as_of.astimezone(timezone(timedelta(hours=9), "Asia/Seoul")).isoformat(),
        "window": {"start_utc": (as_of - timedelta(days=7)).astimezone(UTC).isoformat(),
                   "end_utc": as_of.astimezone(UTC).isoformat()},
        "scope": universe.get("description", "고정 관찰 목록"),
        "categories": {category: [] for category in CATEGORY_LABELS},
        "universe_counts": {category: len(universe[category]) for category in CATEGORY_LABELS},
        "shortlist_size": shortlist_size, "exclusions": [], "api_failures": [],
        "news_provider": news_provider,
        "methodology": {
            "return": "거래소 현지 날짜로 7일 전 당일 또는 직전 완료 종가 대비 최근 완료 종가. 주식·ETF는 조정 종가 우선, 선물은 연속선물 종가.",
            "latest_session": "주식·ETF의 마지막 거래일 일봉이 비어 있거나 거래량이 없거나 값이 맞지 않으면 같은 출처의 장 마감 시세(종가·거래량)를 사용합니다. 그날이 배당락일이면 배당이 수익률에 아직 반영되지 않았을 수 있습니다. 원자재 선물은 마지막 일봉이 비어 있으면 직전 거래일까지 집계합니다.",
            "volume": "최근 7일에 해당하는 완료 거래일의 일평균 거래량 ÷ 그 기간 이전 20개 완료 거래일의 일평균 거래량. 거래량이 0으로 기록된 날은 양쪽 평균에서 뺍니다.",
            **({"contract": f"{contract_names} 선물은 연속선물 대신 거래가 가장 많은 결제월의 종가와 거래량을 씁니다."} if contract_names else {}),
            "selection": f"각 범주의 관찰 목록을 수익률·거래량 비율의 동등 가중 백분위로 선별한 상위 {shortlist_size}개에 뉴스 집계. 뉴스만 급증한 종목은 제외될 수 있음.",
            "ranking": "선별 후 검증된 후보 내 수익률·거래량 비율·뉴스 기사 수의 백분위 점수를 동일 가중 평균. 동점은 평균 순위. 점수는 다른 범주와 비교 불가.",
            "news": ("Google News RSS 검색 결과에서 게시 시각이 최근 7일 [시작, 종료) 범위에 해당하는 고유 기사를 수집합니다. GUID·기사 링크로 중복을 제거합니다. 검색 피드는 최대 약 100개로 제한되는 표본이며 전체 뉴스·전체 언급량이 아닙니다. 모든 후보에 같은 제공자를 사용합니다." if is_rss else "GDELT TimelineVolRaw, 직전 정시를 기준으로 최대 7일, smoothing=0. 최대 1시간의 후행 누락은 모든 후보를 같은 실제 집계 종료 시점으로 맞추고 표시합니다. 내부 시간 누락은 허용하지 않습니다. 전체 인터넷 언급량이나 전수 뉴스 수가 아닙니다."),
            "minimum": "각 범주에서 가격·거래량·뉴스를 모두 검증한 항목이 최소 3개일 때만 정상 리포트로 발송 가능.",
        },
        "sources": [
            {"name": "Yahoo Finance 공개 일봉", "url": "https://finance.yahoo.com/", "kind": "unofficial_public_chart_feed", "real_time_verified": False},
            ({"name": "Google News RSS 검색", "url": "https://news.google.com/", "kind": "capped_sampled_search_articles", "exhaustive": False} if is_rss else {"name": "GDELT DOC 2.0", "url": "https://blog.gdeltproject.org/gdelt-2-0-api-now-supports-raw-result-counts/", "kind": "monitored_matching_news_articles"}),
        ],
        "limitations": [
            "무료 공개 피드에 기반한 연구용 보고서입니다. 실시간·거래소 전수 커버리지·무중단 서비스·정확성 100%를 보장하지 않습니다.",
            "원자재는 실물 현물가격이 아니라 선물 가격입니다. Yahoo의 최근월 연속선물을 쓰는 품목은 계약 교체 시점을 검증하지 못하므로 수익률에 롤오버 효과가 포함될 수 있습니다.",
            "산업 수익률·거래량은 표시된 ETF의 대리 지표이며 산업 전체를 직접 합산한 수치가 아닙니다.",
            "종목별 거래소·통화·휴장일과 마지막 완료 세션이 다릅니다. 환율을 통일하지 않은 현지 통화 수익률입니다.",
            ("뉴스 수는 Google News RSS 영문 검색에서 수집한 최근 7일 고유 기사 수입니다. 검색 결과 상한·검색 순위·지역 설정(en-US/US)과 색인 지연에 영향을 받으며 전체 기사·전체 언급량을 뜻하지 않습니다. 100개 이상 피드는 상한 도달 가능성을 표시합니다." if is_rss else "뉴스 집계는 고정 영문 검색식과 GDELT의 보도 수집 범위에 영향을 받으며 동명이인·중복 보도·언어별 편향이 남을 수 있습니다."),
            "미국 주식·ETF와 원자재 선물은 2026~2028년 미국 휴장 일정을 반영합니다. 그 밖의 시장은 거래소 현지 정규장과 평일을 기준으로 검증하므로 휴장 주간의 일부 종목은 제외될 수 있습니다.",
            "일반적인 데이터 분석 자료이며 투자 권유·개인별 금융 자문·주문 실행을 제공하지 않습니다.",
        ],
    }
    progress("collect", {"status": "started", "as_of": report["generated_at_utc"]})
    for category in CATEGORY_LABELS:
        assets = universe[category]
        if len({asset["symbol"] for asset in assets}) != len(assets):
            raise ValueError(f"Duplicate symbols in {category}")
        rows = []
        # Yahoo price requests can be independent; GDELT calls below remain
        # serialized and rate-limited by HttpClient.
        def fetch(asset):
            payload = client.get_json(yahoo_url(asset["symbol"]), context=f"market:{asset['symbol']}")
            return market_metrics(payload, asset, as_of, fetch_contract_charts(client, asset, as_of))
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = {pool.submit(fetch, asset): asset for asset in assets}
            for future in as_completed(futures):
                asset = futures[future]
                try:
                    rows.append(future.result())
                    progress("collect", {"category": category, "symbol": asset["symbol"], "status": "price_validated"})
                except (DataError, ValueError, OverflowError) as error:
                    detail = str(error) if isinstance(error, DataError) else type(error).__name__
                    report["exclusions"].append({"category": category, "symbol": asset["symbol"], "stage": "market", "reason": "price_or_volume_validation_failed", "detail": detail})
                    progress("collect", {"category": category, "symbol": asset["symbol"], "status": "excluded", "detail": detail})
                    if any(f.get("context") == f"market:{asset['symbol']}" for f in getattr(client, "failures", [])):
                        progress("api_failure", {"category": category, "symbol": asset["symbol"], "stage": "market", "status": "failed_after_retries"})
        shortlist = rank_rows(rows, with_news=False)[:shortlist_size]
        complete = []
        for row in shortlist:
            try:
                url = google_news_url(row["news_query"]) if is_rss else gdelt_url(row["news_query"], as_of)
                if is_rss:
                    payload = client.get_xml(url, context=f"news:{row['symbol']}")
                    row.update(parse_google_news_rss(payload, as_of))
                else:
                    payload = client.get_json(url, context=f"news:{row['symbol']}")
                    row.update(parse_news_count(payload, as_of))
                row["news_source_url"] = url
                complete.append(row)
                progress("collect", {"category": category, "symbol": row["symbol"], "status": "news_validated"})
            except (DataError, ValueError, OverflowError):
                report["exclusions"].append({"category": category, "symbol": row["symbol"], "stage": "news", "reason": "news_unavailable_or_invalid_not_zero_filled"})
                progress("api_failure", {"category": category, "symbol": row["symbol"], "stage": "news", "status": "failed"})
                exhausted = next((failure for failure in reversed(getattr(client, "failures", []))
                    if failure.get("context") == f"news:{row['symbol']}"), None)
                reason = exhausted.get("reason", "") if exhausted else ""
                backend_unavailable = reason in {"network_error", "http_429"} or (reason.startswith("http_5") and len(reason) == 8)
                if backend_unavailable:
                    # A required host has already exhausted its three attempts.
                    # Stop the run now; trying every other query would amplify
                    # rate limiting and postpone the user's failure notice.
                    report["categories"][category] = rank_rows(complete, with_news=True)
                    report["api_failures"] = list(getattr(client, "failures", []))
                    report["status"] = "validation_failed"
                    failed = [key for key, rows in report["categories"].items() if len(rows) < 3]
                    if category not in failed:
                        failed.append(category)
                    report["validation"] = {"passed": False, "failed_categories": failed,
                        "all_required_metrics_present": False, "live_data_verified": False,
                        "reason": "required_news_backend_unavailable_after_retries"}
                    report["backend_failure"] = {"provider": news_provider, "context": exhausted["context"],
                        "reason": reason, "attempts": exhausted.get("attempts", 3), "circuit_open": True}
                    progress("validate", {"status": "failed", "reason": "required_news_backend_unavailable_after_retries"})
                    raise ReportValidationError(f"Required {news_provider} news backend unavailable after retries; run stopped", report)
        report["categories"][category] = rank_rows(complete, with_news=True)
        progress("validate", {"category": category, "validated_items": len(complete), "required": 3})
    all_rows = [row for rows in report["categories"].values() for row in rows]
    if all_rows and not is_rss:
        # Equalize even a bounded indexing lag across every candidate before
        # ranking. Comparing 167-hour and 168-hour raw counts would bias scores.
        common_end = min(row["news_coverage_end_exclusive_utc"] for row in all_rows)
        requested_end = all_rows[0]["news_window_end_utc"]
        missing_hours = int((datetime.fromisoformat(requested_end) - datetime.fromisoformat(common_end)).total_seconds() / 3600)
        report["news_coverage"] = {"start_inclusive_utc": all_rows[0]["news_window_start_utc"],
            "end_exclusive_utc": common_end, "requested_end_exclusive_utc": requested_end,
            "missing_trailing_hours": missing_hours, "covered_hours": 168 - missing_hours,
            "complete_168_hours": missing_hours == 0}
        for row in all_rows:
            row["news_articles"] = sum(count for stamp, count in row["news_interval_counts"].items() if stamp < common_end)
            row["news_coverage_end_exclusive_utc"] = common_end
            row["news_missing_trailing_hours"] = missing_hours
            row["news_coverage_complete"] = missing_hours == 0
        for category, rows in report["categories"].items():
            report["categories"][category] = rank_rows(rows, with_news=True)
    elif all_rows:
        report["news_sampling"] = {"provider": "google_news_rss", "exhaustive": False,
            "period_start_inclusive_utc": all_rows[0]["news_window_start_utc"],
            "period_end_exclusive_utc": all_rows[0]["news_window_end_utc"],
            "feed_item_cap": 100, "capped_candidates": [row["symbol"] for row in all_rows if row["news_capped"]],
            "definition": "Google News RSS 검색에서 수집한 최근7일 고유 기사수; 전체언급량 아님"}
    failed_categories = [key for key, rows in report["categories"].items() if len(rows) < 3]
    if not failed_categories and "stock_sectors" in universe:
        section = collect_stock_sectors(universe["stock_sectors"], as_of, client, progress)
        report["stock_sectors"] = section
        progress("validate", {"category": "stock_sectors", "validated_items": section["verified_count"],
                               "total_items": section["total_count"]})
    report["api_failures"] = list(getattr(client, "failures", []))
    report["exclusions"].sort(key=lambda item: (item["category"], item["symbol"], item["stage"]))
    report["status"] = "validation_failed" if failed_categories else "validated"
    report["validation"] = {"passed": not failed_categories, "failed_categories": failed_categories,
                            "all_required_metrics_present": not failed_categories,
                            "live_data_verified": False}
    if failed_categories:
        raise ReportValidationError("Fewer than 3 fully validated items in: " + ", ".join(failed_categories), report)
    report["insights"] = _insights(report)
    progress("draft", {"status": "ready", "categories": {key: len(rows) for key, rows in report["categories"].items()}})
    return report


def _insights(report):
    insights = []
    for category, rows in report["categories"].items():
        if not rows:
            continue
        leader = rows[0]
        volume_leader = max(rows, key=lambda row: row["volume_ratio"])
        insights.append(f"{CATEGORY_LABELS[category]}의 관찰 후보 중 종합 점수 1위는 {leader['name']}({leader['symbol']})입니다. 주간 수익률 {leader['return_pct']:+.2f}%, 거래량 {leader['volume_ratio']:.2f}배, 일치 뉴스 {leader['news_articles']:,}건입니다.")
        if volume_leader["symbol"] != leader["symbol"]:
            insights.append(f"같은 후보 내 거래량 비율은 {volume_leader['name']}이 {volume_leader['volume_ratio']:.2f}배로 가장 높습니다.")
    return insights


def render_markdown(report: dict) -> str:
    text = ["# 글로벌 시장 데이터 리포트", "", f"작성 시각(한국): {report['generated_at_kst']}",
            "", f"검증 상태: **{report['status']}**", "", report["scope"], ""]
    if report.get("news_coverage"):
        coverage = report["news_coverage"]
        text += [f"뉴스 실제 집계 범위(UTC): {coverage['start_inclusive_utc']} 이상 ~ {coverage['end_exclusive_utc']} 미만 · {coverage['covered_hours']}시간 · 후행 누락 {coverage['missing_trailing_hours']}시간. 모든 후보에 동일한 범위를 적용했습니다.", ""]
    if report.get("news_sampling"):
        sample = report["news_sampling"]
        text += [f"뉴스 표본: Google News RSS · 게시 시각(UTC) {sample['period_start_inclusive_utc']} 이상 ~ {sample['period_end_exclusive_utc']} 미만. 검색별 최대 약 100개 피드의 고유 기사 수이며 전체 언급량이 아닙니다. 상한 도달 가능 후보 {len(sample['capped_candidates'])}개.", ""]
    if report["status"] != "validated":
        text += ["**검증 미완료: 이 초안은 정상 시장 리포트로 발송할 수 없습니다.**", ""]
    if "stock_sectors" in report:
        text += render_sector_markdown(report["stock_sectors"])
    text += ["## 핵심 관찰", ""]
    text += ["- " + line for line in report.get("insights", [])] or ["- 검증된 인사이트가 없습니다."]
    for category, label in CATEGORY_LABELS.items():
        text += ["", "## " + label, "", "| 종목·지표 | 최근 1주 수익률 | 거래량 비율 | 수집 기사 수 | 점수 | 최종 완료 세션 |", "|---|---:|---:|---:|---:|---|"]
        for row in report["categories"][category]:
            name = str(row["name"]).replace("|", "\\|")
            count = f"[{row['news_articles']:,}]({row['news_source_url']})"
            if row.get("news_capped"):
                count += " · 표본 상한 가능"
            text.append(f"| [{name} · {row['symbol']}]({row['source_url']}) | {row['return_pct']:+.2f}% | {row['volume_ratio']:.2f}배 | {count} | {row['score']:.1f} | {row['latest_session']} |")
    text += ["", "## 계산 방법", ""]
    text += [f"- {value}" for value in report["methodology"].values()]
    text += ["", "## 데이터 범위와 한계", ""]
    text += ["- " + line for line in report["limitations"]]
    if report.get("exclusions"):
        text += ["", f"제외 항목: {len(report['exclusions'])}개. 자세한 원인은 report.json에 기록했습니다."]
    text += ["", "## 출처", ""]
    text += [f"- [{source['name']}]({source['url']})" for source in report["sources"]]
    return "\n".join(text) + "\n"


def render_html(report: dict, *, for_email: bool = False) -> str:
    esc = html.escape
    sections = []
    for category, label in CATEGORY_LABELS.items():
        rows = []
        for row in report["categories"][category]:
            rows.append("<tr>" + f"<td><a href=\"{esc(row['source_url'], quote=True)}\">{esc(row['name'])}</a><br><small>{esc(row['symbol'])}</small></td>"
                        + f"<td>{row['return_pct']:+.2f}%</td><td>{row['volume_ratio']:.2f}배</td>"
                        + f"<td><a href=\"{esc(row['news_source_url'], quote=True)}\">{row['news_articles']:,}</a>{'<br><small>표본 상한 가능</small>' if row.get('news_capped') else ''}</td><td>{row['score']:.1f}</td><td>{esc(row['latest_session'])}</td></tr>")
        sections.append(f"<h2>{esc(label)}</h2><table><thead><tr><th>종목·지표</th><th>1주 수익률</th><th>거래량 비율</th><th>수집 기사</th><th>점수</th><th>최종 세션</th></tr></thead><tbody>{''.join(rows)}</tbody></table>")
    insights = "".join(f"<li>{esc(line)}</li>" for line in report.get("insights", []))
    methodology = "".join(f"<li>{esc(value)}</li>" for value in report["methodology"].values())
    limitations = "".join(f"<li>{esc(line)}</li>" for line in report["limitations"])
    sources = "".join(f"<li><a href=\"{esc(s['url'], quote=True)}\">{esc(s['name'])}</a></li>" for s in report["sources"])
    warning = "" if report["status"] == "validated" else "<p class=\"warning\">검증 미완료 초안입니다. 정상 시장 리포트로 발송할 수 없습니다.</p>"
    coverage_note = ""
    if report.get("news_coverage"):
        coverage = report["news_coverage"]
        coverage_note = f"<p class=\"meta\">뉴스 실제 집계 범위(UTC): {esc(coverage['start_inclusive_utc'])} 이상 ~ {esc(coverage['end_exclusive_utc'])} 미만 · {coverage['covered_hours']}시간 · 후행 누락 {coverage['missing_trailing_hours']}시간. 모든 후보에 동일한 범위를 적용했습니다.</p>"
    if report.get("news_sampling"):
        sample = report["news_sampling"]
        coverage_note = f"<p class=\"meta\">뉴스 표본: Google News RSS · 게시 시각(UTC) {esc(sample['period_start_inclusive_utc'])} 이상 ~ {esc(sample['period_end_exclusive_utc'])} 미만. 검색별 최대 약 100개 피드의 고유 기사 수이며 전체 언급량이 아닙니다. 상한 도달 가능 후보 {len(sample['capped_candidates'])}개.</p>"
    sector_html = render_sector_html(report["stock_sectors"], for_email=for_email) if "stock_sectors" in report else ""
    return f'''<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>글로벌 시장 데이터 리포트</title>
<style>body{{margin:0;background:#f3f5f8;color:#182334;font:15px/1.65 Arial,'Malgun Gothic',sans-serif}}.wrap{{max-width:1040px;margin:auto;padding:28px 20px;background:white}}h1{{font-size:27px}}h2{{font-size:19px;margin-top:30px}}table{{width:100%;border-collapse:collapse;font-size:13px}}th{{background:#173454;color:white;text-align:left}}td,th{{padding:10px;border-bottom:1px solid #dfe6ee}}a{{color:#1763a2}}small,.meta{{color:#526477}}.warning{{background:#fff2d5;padding:16px}}li{{margin-bottom:8px}}@media (prefers-reduced-motion: reduce){{.sector-alert-motion{{display:none!important}}}}</style></head><body><main class="wrap">
<h1>글로벌 시장 데이터 리포트</h1><p class="meta">작성 시각(한국): {esc(report['generated_at_kst'])}<br>무료 공개 데이터 · 검증 상태: {esc(report['status'])}</p><p>{esc(report['scope'])}</p>{warning}
{sector_html}<h2>핵심 관찰</h2><ul>{insights}</ul>{''.join(sections)}<h2>계산 방법</h2><ul>{methodology}</ul>{coverage_note}<h2>데이터 범위와 한계</h2><ul>{limitations}</ul><p>제외 항목: {len(report.get('exclusions', []))}개. 상세 검증 기록은 report.json에 저장됩니다.</p><h2>출처</h2><ul>{sources}</ul></main></body></html>'''


def write_report(report: dict, output_dir: Path) -> dict[str, Path]:
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    files = {"json": output_dir / "report.json", "html": output_dir / "report.html", "markdown": output_dir / "report.md"}
    bodies = {"json": json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False),
              "html": render_html(report), "markdown": render_markdown(report)}
    for kind, path in files.items():
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(bodies[kind], encoding="utf-8")
        temporary.replace(path)
    return files
