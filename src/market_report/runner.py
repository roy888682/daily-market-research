"""Persist the four reporting stages; send only fully validated reports."""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .mail import SMTPConfig, MailConfigurationError, send_report, send_failure_notification
from .report import ReportValidationError, build_report, render_html, write_report

UTC = timezone.utc
KST = timezone(timedelta(hours=9), "Asia/Seoul")
ROOT = Path(__file__).resolve().parents[2]


def save_delivery_receipt(directory, delivery):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "delivery-receipt.json"
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(delivery, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


class RunState:
    def __init__(self, directory: Path, *, send: bool):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "state.json"
        self.value = {
            "started_at_utc": datetime.now(UTC).isoformat(),
            "mode": "send" if send else "dry_run",
            "status": "started", "email_sent": False,
            "stages": {key: {"status": "pending"} for key in
                       ("collect", "validate", "draft", "send_and_log")},
            "notifications": [], "last_event": None,
        }
        self.save()

    def save(self):
        temporary = self.path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(self.value, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.path)

    def event(self, stage, details):
        event = {"at_utc": datetime.now(UTC).isoformat(), "stage": stage, **details}
        self.value["last_event"] = event
        if stage in self.value["stages"]:
            self.value["stages"][stage] = dict(details)
        with (self.directory / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")
        self.save()
        print(json.dumps(event, ensure_ascii=False), flush=True)


def run_pipeline(universe: Path, directory: Path, *, send=False,
                 builder=build_report, sender=send_report,
                 notifier=send_failure_notification, config_loader=SMTPConfig.from_env):
    # Local reruns against the same result directory cannot accidentally resend.
    existing = directory / "state.json"
    if existing.exists():
        old = json.loads(existing.read_text(encoding="utf-8"))
        previous = old.get("delivery", {})
        if old.get("email_sent") or previous.get("server_accepted") or previous.get("status") == "delivery_unknown":
            save_delivery_receipt(directory, previous or {"status": "server_accepted"})
    # Receipts survive subsequent dry-run state replacement.
    if send and (directory / "delivery-receipt.json").exists():
        print("Previous send accepted or outcome unknown; refusing automatic resend.")
        return 4
    state = RunState(directory, send=send)
    config = None
    if send:
        try:
            config = config_loader()
        except (MailConfigurationError, ValueError):
            state.value["status"] = "setup_required"
            state.event("send_and_log", {"status": "blocked", "error_code": "missing_or_invalid_smtp_credentials"})
            return 2

    def notify(code):
        if not send or state.value["notifications"]:
            return
        result = notifier(code, config=config)
        state.value["notifications"].append(result.to_dict())
        state.event("notification", {"status": result.status, "error_code": result.error_code})

    def progress(stage, details):
        state.event(stage, details)
        if stage == "api_failure":
            # Notify as soon as retries are exhausted, once per run, then retain
            # all further failures in state/events rather than flooding mail.
            notify("market_data_failed")

    try:
        report = builder(universe, progress=progress)
    except ReportValidationError as error:
        write_report(error.report, directory)
        state.value["status"] = "validation_failed"
        state.event("validate", {"status": "failed", "categories": error.report["validation"]["failed_categories"]})
        notify("validation_failed")
        return 1
    except Exception:
        # Exception text may contain request payloads. Keep only a fixed code.
        state.value["status"] = "failed"
        state.event("collect", {"status": "failed", "error_code": "pipeline_failed"})
        notify("pipeline_failed")
        return 1

    files = write_report(report, directory)
    for stage in ("collect", "validate", "draft"):
        state.event(stage, {"status": "complete"})
    state.value["report_files"] = {key: path.name for key, path in files.items()}
    if not send:
        state.value["status"] = "dry_run_validated"
        state.event("send_and_log", {"status": "skipped", "reason": "dry_run"})
        return 0

    subject = "[일일 시장 리서치] " + datetime.now(KST).strftime("%Y-%m-%d")
    state.event("send_and_log", {"status": "sending"})
    result = sender(subject, files["markdown"].read_text(encoding="utf-8"),
                    render_html(report, for_email=True), config=config)
    if result.server_accepted or result.status == "delivery_unknown":
        save_delivery_receipt(directory, result.to_dict())
    state.value["delivery"] = result.to_dict()
    state.value["email_sent"] = result.accepted
    state.value["status"] = "email_server_accepted" if result.accepted else result.status
    state.event("send_and_log", {"status": result.status, "message_id": result.message_id,
                                 "error_code": result.error_code, "delivered": None})
    if not result.accepted:
        notify("mail_failed")
        return 3
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="무료 공개 데이터로 시장 리포트 작성; --send를 지정해야 이메일 발송")
    parser.add_argument("--send", action="store_true")
    parser.add_argument("--universe", type=Path, default=ROOT / "config" / "universe.json")
    parser.add_argument("--output", type=Path, default=ROOT / "reports" / datetime.now(KST).strftime("%Y-%m-%d"))
    args = parser.parse_args(argv)
    result = run_pipeline(args.universe, args.output, send=args.send)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as stream:
            stream.write("## 시장 리서치 실행 결과\n\n")
            stream.write(f"종료 코드: `{result}`. 보고서와 단계별 상태는 실행 artifact에서 확인하세요.\n")
            stream.write("SMTP 서버 접수는 수신함 최종 배달 확인과 구분합니다.\n")
    return result
