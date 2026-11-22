"""Free SMTP transport with conservative retrying and sanitized status results.

An SMTP 250 response means server acceptance, never proof of inbox delivery.
No request retries are made after DATA may have submitted a message.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from email import policy
from email.message import EmailMessage
from email.utils import format_datetime, getaddresses, make_msgid
import os
import re
import smtplib
import ssl
import time
from typing import Callable, Mapping

from .sector_view import ALERT_CID, ALERT_GIF


MAX_ATTEMPTS = 3  # Initial attempt plus no more than two retries.


class MailConfigurationError(ValueError):
    """A fixed message is safe to expose; environment contents are never echoed."""


def _addresses(value: str) -> tuple[str, ...]:
    if not isinstance(value, str) or any(c in value for c in "\r\n"):
        raise MailConfigurationError("invalid_mail_address")
    entries = getaddresses([value])
    addresses = tuple(address for _, address in entries)
    if not addresses or any(
        not address.isascii() or not re.fullmatch(r"[^\s@,<>]+@[^\s@,<>]+\.[^\s@,<>]+", address)
        for address in addresses
    ):
        raise MailConfigurationError("invalid_mail_address")
    return tuple(dict.fromkeys(addresses))


@dataclass(frozen=True)
class SMTPConfig:
    username: str
    password: str = field(repr=False)
    host: str = "smtp.gmail.com"
    port: int = 465
    recipients: tuple[str, ...] = ("ykhan@dacpole.com",)
    timeout: int = 30

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "SMTPConfig":
        source = os.environ if environ is None else environ
        username = source.get("SMTP_USERNAME", "").strip()
        password = source.get("SMTP_PASSWORD", "")
        host = source.get("SMTP_HOST", "smtp.gmail.com").strip()
        try:
            port = int(source.get("SMTP_PORT", "465"))
        except (TypeError, ValueError):
            raise MailConfigurationError("invalid_smtp_port") from None
        if not username or not password:
            raise MailConfigurationError("missing_smtp_credentials")
        if len(_addresses(username)) != 1:
            raise MailConfigurationError("invalid_smtp_username")
        if not re.fullmatch(r"[A-Za-z0-9._-]+", host) or not 1 <= port <= 65535:
            raise MailConfigurationError("invalid_smtp_endpoint")
        recipients = _addresses(source.get("REPORT_TO", "ykhan@dacpole.com"))
        return cls(username=username, password=password, host=host, port=port, recipients=recipients)


@dataclass(frozen=True)
class DeliveryResult:
    status: str
    message_id: str | None
    attempts: int
    server_accepted: bool = False
    refused_addresses: tuple[str, ...] = ()
    error_code: str | None = None
    accepted_at_utc: str | None = None
    delivered: bool | None = None

    @property
    def accepted(self) -> bool:
        return self.server_accepted and not self.refused_addresses

    def to_dict(self) -> dict:
        result = asdict(self)
        result["accepted"] = self.accepted
        result["refused_addresses"] = list(self.refused_addresses)
        return result


def _make_message(config: SMTPConfig, subject: str, text_body: str, html_body: str | None) -> EmailMessage:
    if not isinstance(subject, str) or any(c in subject for c in "\r\n"):
        raise MailConfigurationError("invalid_subject")
    if not isinstance(text_body, str) or not text_body.strip():
        raise MailConfigurationError("empty_email_body")
    # Validate config objects supplied directly as well as environment-derived ones.
    if not config.password or len(_addresses(config.username)) != 1:
        raise MailConfigurationError("invalid_smtp_credentials")
    if not config.recipients or any(len(_addresses(address)) != 1 for address in config.recipients):
        raise MailConfigurationError("invalid_mail_address")
    message = EmailMessage(policy=policy.SMTP)
    message["From"] = config.username
    message["To"] = ", ".join(config.recipients)
    message["Subject"] = subject
    message["Date"] = format_datetime(datetime.now(timezone.utc))
    # Avoid the local computer's possibly non-ASCII hostname in Message-ID.
    message["Message-ID"] = make_msgid(domain=config.username.rsplit("@", 1)[-1])
    message.set_content(text_body)
    if html_body is not None:
        if not isinstance(html_body, str):
            raise MailConfigurationError("invalid_html_body")
        message.add_alternative(html_body, subtype="html")
        if f'src="cid:{ALERT_CID}"' in html_body:
            message.get_body(("html",)).add_related(
                ALERT_GIF.read_bytes(), maintype="image", subtype="gif",
                cid=f"<{ALERT_CID}>", disposition="inline")
    return message


def _default_smtp_factory(config: SMTPConfig):
    if config.port == 465:
        return smtplib.SMTP_SSL(config.host, config.port, timeout=config.timeout, context=ssl.create_default_context())
    return smtplib.SMTP(config.host, config.port, timeout=config.timeout)


def _authenticate(connection, config: SMTPConfig) -> None:
    connection.ehlo()
    if config.port != 465:
        connection.starttls(context=ssl.create_default_context())
        connection.ehlo()
    connection.login(config.username, config.password)


def _pre_data_error(error: Exception) -> tuple[str, bool]:
    """Classify by type/status only; never expose server exception text."""
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return "smtp_authentication_failed", False
    if isinstance(error, smtplib.SMTPResponseException):
        return ("smtp_temporary_rejection", True) if 400 <= error.smtp_code < 500 else ("smtp_rejected", False)
    if isinstance(error, (OSError, TimeoutError, smtplib.SMTPServerDisconnected)):
        return "smtp_connection_failed", True
    return "smtp_protocol_failed", False


def _close_quietly(connection) -> None:
    if connection is not None:
        try:
            # QUIT failure after an accepted DATA must not change the accepted result.
            connection.close()
        except Exception:
            pass


def send_report(
    subject: str,
    text_body: str,
    html_body: str | None = None,
    *,
    config: SMTPConfig | None = None,
    smtp_factory: Callable | None = None,
    sleeper: Callable[[float], None] = time.sleep,
) -> DeliveryResult:
    """Send once; retry only definite failures before entering DATA.

    `smtp_factory(config)` is injectable for offline tests. The same Message-ID
    is preserved on safe pre-DATA retries. Raw SMTP replies are discarded.
    """
    try:
        config = SMTPConfig.from_env() if config is None else config
        message = _make_message(config, subject, text_body, html_body)
        wire_message = message.as_bytes()
    except Exception:
        return DeliveryResult("failed", None, 0, error_code="mail_configuration_invalid")
    message_id = str(message["Message-ID"])
    factory = _default_smtp_factory if smtp_factory is None else smtp_factory
    for attempt in range(1, MAX_ATTEMPTS + 1):
        connection = None
        data_started = False
        refused = []
        try:
            connection = factory(config)
            _authenticate(connection, config)
            code, _ = connection.mail(config.username)
            if code != 250:
                raise smtplib.SMTPSenderRefused(code, b"sender rejected", config.username)
            accepted_recipients = []
            temporary_refusal = False
            for recipient in config.recipients:
                code, _ = connection.rcpt(recipient)
                if code in (250, 251, 252):
                    accepted_recipients.append(recipient)
                else:
                    refused.append(recipient)
                    temporary_refusal = temporary_refusal or 400 <= code < 500
            if not accepted_recipients:
                if temporary_refusal:
                    raise smtplib.SMTPResponseException(450, b"temporary recipient rejection")
                return DeliveryResult("failed", message_id, attempt, refused_addresses=tuple(refused), error_code="smtp_recipients_refused")
            # If DATA is entered, any lost connection may mean the message was
            # queued. Retrying here could send a duplicate research report.
            data_started = True
            code, _ = connection.data(wire_message)
            if code != 250:
                return DeliveryResult("failed", message_id, attempt, refused_addresses=tuple(refused), error_code="smtp_data_rejected")
            return DeliveryResult(
                "server_accepted", message_id, attempt, server_accepted=True,
                refused_addresses=tuple(refused),
                error_code="some_recipients_refused" if refused else None,
                accepted_at_utc=datetime.now(timezone.utc).isoformat(),
            )
        except Exception as error:
            if data_started:
                if isinstance(error, smtplib.SMTPDataError):
                    return DeliveryResult("failed", message_id, attempt, refused_addresses=tuple(refused), error_code="smtp_data_rejected")
                return DeliveryResult("delivery_unknown", message_id, attempt, refused_addresses=tuple(refused), error_code="smtp_data_outcome_unknown")
            error_code, retryable = _pre_data_error(error)
            if not retryable or attempt == MAX_ATTEMPTS:
                return DeliveryResult("failed", message_id, attempt, refused_addresses=tuple(refused), error_code=error_code)
        finally:
            _close_quietly(connection)
        sleeper(attempt)
    # Defensive fallback; the bounded loop always returns above.
    return DeliveryResult("failed", message_id, MAX_ATTEMPTS, error_code="smtp_connection_failed")


_SAFE_FAILURES = {
    "market_data_failed": "시장 데이터 수집에 실패했습니다.",
    "validation_failed": "데이터 검증에 실패했습니다.",
    "report_failed": "리포트 작성에 실패했습니다.",
    "mail_failed": "리포트 이메일 전송에 실패했습니다.",
    "pipeline_failed": "리포트 작업이 완료되지 않았습니다.",
}


def send_failure_notification(error_code: str = "pipeline_failed", *, config: SMTPConfig | None = None, smtp_factory=None, sleeper=time.sleep) -> DeliveryResult:
    """Send fixed safe text, not an exception string that might contain secrets."""
    safe_code = error_code if error_code in _SAFE_FAILURES else "pipeline_failed"
    body = (
        "글로벌 시장 리서치 작업 실패 알림\n\n"
        + _SAFE_FAILURES[safe_code]
        + "\n오류 분류: " + safe_code
        + "\n상세 내용은 비밀정보를 제외한 작업 로그에서 확인해주세요.\n"
    )
    return send_report("[실패 알림] 글로벌 시장 리서치", body, config=config, smtp_factory=smtp_factory, sleeper=sleeper)
