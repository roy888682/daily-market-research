import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from market_report.mail import DeliveryResult, MailConfigurationError
from market_report.runner import run_pipeline


class RunnerTests(unittest.TestCase):
    def test_missing_mail_config_stops_before_fetch_or_send(self):
        with tempfile.TemporaryDirectory() as folder:
            def missing():
                raise MailConfigurationError("missing")
            def never(*args, **kwargs):
                self.fail("Must not fetch or send without credentials")
            code = run_pipeline(Path("unused"), Path(folder), send=True,
                                builder=never, sender=never, config_loader=missing)
            self.assertEqual(code, 2)
            state = json.loads((Path(folder) / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "setup_required")
            self.assertFalse(state["email_sent"])

    def test_prior_ambiguous_delivery_blocks_resend(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "state.json").write_text(json.dumps({"delivery": {"status": "delivery_unknown"}}))
            self.assertEqual(run_pipeline(Path("unused"), path, send=True), 4)

    def test_dry_run_never_calls_mail_and_persists_stages(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            with patch("market_report.runner.write_report") as writer:
                writer.return_value = {"html": path / "report.html"}
                code = run_pipeline(Path("unused"), path, builder=lambda *a, **k: {},
                                    sender=lambda *a, **k: self.fail("Unexpected email"))
            self.assertEqual(code, 0)
            state = json.loads((path / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "dry_run_validated")
            self.assertFalse(state["email_sent"])
            self.assertEqual(state["stages"]["send_and_log"]["status"], "skipped")

    def test_dry_run_cannot_erase_prior_delivery_guard(self):
        for prior in ({"email_sent": True}, {"delivery": {"status": "delivery_unknown"}}):
            with self.subTest(prior=prior), tempfile.TemporaryDirectory() as folder:
                path = Path(folder)
                (path / "state.json").write_text(json.dumps(prior), encoding="utf-8")
                with patch("market_report.runner.write_report") as writer:
                    writer.return_value = {"html": path / "report.html"}
                    self.assertEqual(run_pipeline(Path("unused"), path, builder=lambda *a, **k: {}), 0)
                self.assertTrue((path / "delivery-receipt.json").exists())
                self.assertEqual(run_pipeline(Path("unused"), path, send=True), 4)

    def test_api_exhaustion_notification_is_immediate_and_once(self):
        calls = []
        def builder(*a, progress, **k):
            progress("api_failure", {"status": "failed_after_retries"})
            self.assertEqual(calls, ["market_data_failed"])
            progress("api_failure", {"status": "failed_after_retries"})
            raise RuntimeError("sensitive provider body")
        def notify(code, **kwargs):
            calls.append(code)
            return DeliveryResult("server_accepted", "<safe@example.com>", 1, server_accepted=True)
        with tempfile.TemporaryDirectory() as folder:
            code = run_pipeline(Path("unused"), Path(folder), send=True, builder=builder,
                                notifier=notify, config_loader=lambda: object())
            self.assertEqual(code, 1)
            self.assertEqual(calls, ["market_data_failed"])
            self.assertNotIn("sensitive", (Path(folder) / "events.jsonl").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
