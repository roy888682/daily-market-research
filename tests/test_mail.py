import json
from pathlib import Path
import smtplib
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from market_report.mail import SMTPConfig, send_failure_notification, send_report


SECRET = "test_app_password_should_never_be_logged"


def config(port=465):
    return SMTPConfig(username="sender@example.com", password=SECRET, port=port)


def server():
    client = Mock()
    client.mail.return_value = (250, b"sender ok")
    client.rcpt.return_value = (250, b"recipient ok")
    client.data.return_value = (250, b"queued")
    return client


class MailTests(unittest.TestCase):
    def test_success_is_server_acceptance_not_delivery(self):
        client = server()
        result = send_report("리포트", "본문", "<p>본문</p>", config=config(), smtp_factory=lambda _: client)
        self.assertTrue(result.accepted)
        self.assertEqual(result.status, "server_accepted")
        self.assertIsNone(result.delivered)
        self.assertEqual(result.attempts, 1)
        self.assertTrue(result.message_id.startswith("<"))
        client.data.assert_called_once()
        self.assertNotIn(SECRET, json.dumps(result.to_dict()))
        self.assertNotIn(SECRET, repr(config()))

    def test_pre_data_connection_failure_gets_at_most_two_retries(self):
        factory = Mock(side_effect=OSError("connection detail " + SECRET))
        sleeps = []
        result = send_report("subject", "body", config=config(), smtp_factory=factory, sleeper=sleeps.append)
        self.assertFalse(result.server_accepted)
        self.assertEqual(factory.call_count, 3)
        self.assertEqual(result.attempts, 3)
        self.assertEqual(sleeps, [1, 2])
        self.assertNotIn(SECRET, json.dumps(result.to_dict()))

    def test_pre_data_retry_then_success(self):
        client = server()
        factory = Mock(side_effect=[OSError("offline"), client])
        result = send_report("subject", "body", config=config(), smtp_factory=factory, sleeper=lambda _: None)
        self.assertTrue(result.accepted)
        self.assertEqual(result.attempts, 2)
        client.data.assert_called_once()

    def test_authentication_failure_is_not_retried_or_exposed(self):
        client = server()
        client.login.side_effect = smtplib.SMTPAuthenticationError(535, SECRET.encode())
        factory = Mock(return_value=client)
        result = send_report("subject", "body", config=config(), smtp_factory=factory)
        self.assertEqual(result.error_code, "smtp_authentication_failed")
        self.assertEqual(factory.call_count, 1)
        client.data.assert_not_called()
        self.assertNotIn(SECRET, json.dumps(result.to_dict()))

    def test_ambiguous_data_disconnect_never_retries(self):
        client = server()
        client.data.side_effect = smtplib.SMTPServerDisconnected("lost final response " + SECRET)
        factory = Mock(return_value=client)
        result = send_report("subject", "body", config=config(), smtp_factory=factory)
        self.assertEqual(result.status, "delivery_unknown")
        self.assertFalse(result.server_accepted)
        self.assertEqual(factory.call_count, 1)
        client.data.assert_called_once()
        self.assertNotIn(SECRET, json.dumps(result.to_dict()))

    def test_explicit_data_rejection_does_not_claim_ambiguous_delivery(self):
        client = server()
        client.data.return_value = (554, b"rejected " + SECRET.encode())
        factory = Mock(return_value=client)
        result = send_report("subject", "body", config=config(), smtp_factory=factory)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error_code, "smtp_data_rejected")
        self.assertEqual(factory.call_count, 1)

    def test_permanent_recipient_refusal_is_sanitized(self):
        client = server()
        client.rcpt.return_value = (550, b"error " + SECRET.encode())
        result = send_report("subject", "body", config=config(), smtp_factory=lambda _: client)
        self.assertEqual(result.refused_addresses, ("ykhan@dacpole.com",))
        self.assertEqual(result.error_code, "smtp_recipients_refused")
        client.data.assert_not_called()
        self.assertNotIn(SECRET, json.dumps(result.to_dict()))

    def test_starttls_on_port_587_before_login(self):
        client = server()
        result = send_report("subject", "body", config=config(587), smtp_factory=lambda _: client)
        self.assertTrue(result.accepted)
        names = [call[0] for call in client.method_calls]
        self.assertLess(names.index("starttls"), names.index("login"))
        self.assertEqual(client.ehlo.call_count, 2)

    def test_failure_notice_does_not_include_arbitrary_error_text(self):
        client = server()
        result = send_failure_notification("https://example.invalid/?key=" + SECRET, config=config(), smtp_factory=lambda _: client)
        self.assertTrue(result.accepted)
        message = client.data.call_args[0][0]
        self.assertNotIn(SECRET.encode(), message)
        self.assertNotIn(b"example.invalid", message)

    def test_environment_defaults_and_no_credentials_error(self):
        parsed = SMTPConfig.from_env({"SMTP_USERNAME": "sender@example.com", "SMTP_PASSWORD": SECRET})
        self.assertEqual(parsed.host, "smtp.gmail.com")
        self.assertEqual(parsed.port, 465)
        self.assertEqual(parsed.recipients, ("ykhan@dacpole.com",))


if __name__ == "__main__":
    unittest.main()
