"""Render comparable sector metrics and evidence for HTML mail and Markdown."""
from base64 import b64encode
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

ALERT_CID = "sector-alert@daily-market-research"
ALERT_GIF = Path(__file__).with_name("sector-alert.gif")
KST = timezone(timedelta(hours=9))


def _summary(section):
    benchmark = section["benchmark"]
    verified = section["verified_count"]
    coverage = f"{verified}/{section['total_count']}개 수익률 확인"
    if benchmark["status"] == "validated":
        market = (f"세계 주식 {benchmark['symbol']} {benchmark['return_pct']:+.2f}%"
                  f" · {benchmark['anchor_session']} ~ {benchmark['latest_session']} (미국 거래일)")
    else:
        market = f"세계 주식 {benchmark['symbol']} 수익률 확인 불가"
    counts = [coverage]
    if verified:
        counts.append(f"{section['advancing_count']}개 상승")
    if section["comparable_count"]:
        counts.append(f"동일 기간 {section['comparable_count']}개 중 {section['outperforming_count']}개 ACWI 상회")
    summary = [market, " · ".join(counts)]
    if verified >= 2:
        first, last = section["rows"][0], section["rows"][verified - 1]
        spread = first["return_pct"] - last["return_pct"]
        summary.append(f"상위 {first['name']} {first['return_pct']:+.2f}% · "
                       f"하위 {last['name']} {last['return_pct']:+.2f}% · 격차 {spread:.2f}%p")
    return summary


def _metric_cells(row):
    if row["status"] != "validated":
        return ("확인 불가", "—", "—")
    relative = row["relative_pp"]
    return (
        f"{row['return_pct']:+.2f}%",
        f"{relative:+.2f}%p" if relative is not None else "—",
        f"{row['volume_ratio']:.2f}배",
    )


def _observation(row):
    if row["status"] != "validated":
        return "일봉 또는 거래량 검증 미완료"
    return (f"마지막 거래일 {row['latest_session']} {row['last_session_return_pct']:+.2f}%"
            f" · 최근 {row['recent_sessions']}거래일 기준")


def _headlines(row):
    limit = 2 if row.get("alert_reasons") else 1
    for article in row.get("news_evidence", [])[:limit]:
        stamp = datetime.fromisoformat(article["published_at_utc"]).astimezone(KST).strftime("%m/%d %H:%M")
        title = article["title"]
        publisher = article.get("publisher", "")
        if publisher:
            title = title.removesuffix(" - " + publisher)
        yield title, article["link"], " · ".join(filter(None, (stamp, publisher)))


def _threshold_text(section):
    limits = section["alert_thresholds"]
    return (f"강조 기준은 주간 변동폭 {limits['week_return_pct']:g}% 이상, "
            f"ACWI와의 수익률 차이 {limits['relative_pp']:g}%p 이상, "
            f"또는 거래량 {limits['volume_ratio']:g}배 이상입니다.")


def _priority_alerts(section):
    limits = section["alert_thresholds"]

    def severity(row):
        return max(abs(row["return_pct"]) / limits["week_return_pct"],
                   abs(row["relative_pp"] or 0) / limits["relative_pp"],
                   row["volume_ratio"] / limits["volume_ratio"])

    flagged = [row for row in section["rows"] if row.get("alert_reasons")]
    return sorted(flagged, key=severity, reverse=True)[:3]


_EXPLANATION = ("미국 상장 글로벌 ETF의 달러 기준 조정 종가를 사용합니다. 부동산은 글로벌 리츠 ETF로 측정합니다. "
                "거래량은 각 ETF의 최근 1주 일평균을 직전 20거래일 평균과 비교합니다. "
                "관련 보도는 섹터와 맞는 제목을 골라 한국 시간으로 표시합니다.")


def render_sector_markdown(section):
    lines = ["## 글로벌 주식 섹터", "", *_summary(section), "", _EXPLANATION, "",
             f"**특이사항 {section['alert_count']}개**", ""]
    lines += [f"- **{row['name']}** · " + " · ".join(row["alert_reasons"]) for row in _priority_alerts(section)]
    lines += ["", _threshold_text(section), "",
              "| 섹터 | 1주 수익률 | ACWI 대비 | 거래량 |", "|---|---:|---:|---:|"]
    for row in section["rows"]:
        name = f"{row['name'].replace('|', '/')} · {row['symbol']}"
        if row.get("source_url"):
            name = f"[{name}]({row['source_url']})"
        lines.append("| " + " | ".join((name, *_metric_cells(row))) + " |")
    lines += ["", "### 섹터별 특이사항과 관련 보도", ""]
    for row in section["rows"]:
        reasons = row.get("alert_reasons")
        prefix = "**[특이사항]** " + " · ".join(reasons) + ". " if reasons else ""
        lines.append(f"- **{row['name']}** {prefix}{_observation(row)}")
        headlines = list(_headlines(row))
        for title, link, attribution in headlines:
            label = escape(title, quote=False).replace("[", "&#91;").replace("]", "&#93;")
            lines.append(f"  - {attribution} · [{label}](<{link}>)")
        if not headlines:
            lines.append("  - 관련 보도 조회 실패" if row.get("news_status") == "unavailable" else "  - 표본에서 관련 제목 미확인")
    lines += ["", f"[글로벌 섹터 ETF 구성]({section['fund_source_url']})", ""]
    return lines


def render_sector_html(section, *, for_email):
    alerts = section["alert_count"]
    callout = f'<p style="margin:14px 0;font-size:14px;color:#475569">특이사항 {alerts}개</p>'
    if alerts:
        image_source = "cid:" + ALERT_CID if for_email else "data:image/gif;base64," + b64encode(ALERT_GIF.read_bytes()).decode("ascii")
        priorities = "<br>".join(f'<b>{escape(row["name"])}</b> · {escape(" · ".join(row["alert_reasons"]))}'
                                 for row in _priority_alerts(section))
        callout = (
            '<div style="margin:14px 0;padding:12px 14px;background-color:#fff1f2;border-left:4px solid #b91c1c">'
            f'<img class="sector-alert-motion" src="{image_source}" width="24" height="24" alt="" '
            'style="vertical-align:middle;margin-right:5px">'
            f'<strong style="vertical-align:middle;color:#991b1b;font-size:16px">특이사항 {alerts}개</strong>'
            f'<p style="margin:4px 0 0;color:#991b1b;font-size:13px">{priorities}</p></div>'
        )
    table_rows = []
    notes = []
    for row in section["rows"]:
        name = escape(row["name"])
        symbol = escape(row["symbol"])
        link = row.get("source_url")
        table_name = f'<a href="{escape(link, quote=True)}">{name}</a>' if link else name
        reasons = row.get("alert_reasons")
        row_style = ' style="background-color:#fff1f2"' if reasons else ""
        metrics = "".join(f'<td style="padding:8px 5px;text-align:right;white-space:nowrap">{metric}</td>'
                          for metric in _metric_cells(row))
        table_rows.append(f'<tr{row_style}><td style="padding:8px 5px">{table_name}'
                          f'<br><small>{symbol}</small></td>{metrics}</tr>')
        reason_html = ""
        note_style = "margin:0 0 8px;padding:8px 10px;border-left:3px solid #dfe6ee"
        if reasons:
            note_style = "margin:0 0 8px;padding:8px 10px;background-color:#fff1f2;border-left:3px solid #b91c1c"
            reason_html = (' <strong style="color:#991b1b">특이사항 · '
                           + escape(" · ".join(reasons)) + "</strong><br>")
        headlines = [
            f'<small style="color:#475569">{escape(attribution)} · '
            f'<a href="{escape(url, quote=True)}">{escape(title)}</a></small>'
            for title, url, attribution in _headlines(row)
        ]
        if not headlines:
            news_status = "관련 보도 조회 실패" if row.get("news_status") == "unavailable" else "표본에서 관련 제목 미확인"
            headlines.append(f'<small style="color:#475569">{news_status}</small>')
        gap = "" if reason_html else "<br>"
        notes.append(f'<div style="{note_style}"><strong>{name}</strong>{reason_html}{gap}'
                     f'{escape(_observation(row))}<br>{"<br>".join(headlines)}</div>')
    summary = "<br>".join(escape(line) for line in _summary(section))
    return (
        '<h2 style="margin:24px 0 8px;font-size:21px">글로벌 주식 섹터</h2>'
        f'<p style="margin:4px 0 12px;font-size:14px;color:#334155">{summary}</p>'
        f'{callout}<table style="width:100%;border-collapse:collapse;font-size:13px">'
        '<thead><tr><th style="padding:8px 5px" scope="col">섹터</th>'
        '<th style="padding:8px 5px;text-align:right" scope="col">1주 수익률</th>'
        '<th style="padding:8px 5px;text-align:right" scope="col">ACWI 대비</th>'
        '<th style="padding:8px 5px;text-align:right" scope="col">거래량</th></tr></thead>'
        f'<tbody>{"".join(table_rows)}</tbody></table>'
        '<h3 style="margin:18px 0 8px;font-size:16px">섹터별 특이사항과 관련 보도</h3>'
        f'{"".join(notes)}'
        f'<p style="font-size:12px;color:#475569">{escape(_EXPLANATION)} {escape(_threshold_text(section))} '
        f'<a href="{escape(section["fund_source_url"], quote=True)}">ETF 구성</a></p>'
    )
