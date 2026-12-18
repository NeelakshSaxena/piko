"""Outgoing email over SMTP, using only the standard library (ADR-030).

Piko keeps its own accounts, so Supabase Auth's built-in mailer (which only sends Supabase Auth's own
messages, and only to the project's team) cannot deliver Piko's mail. Any SMTP service works here,
including the one an operator configures as Supabase's "custom SMTP". Nothing here logs an address,
a message body, or a credential.
"""

import smtplib
import ssl
from email.message import EmailMessage
from typing import Protocol

from app.core.config import Settings


class MailError(Exception):
    """Sending failed. The message never contains the address, body, or credentials."""


class Mailer(Protocol):
    def send(self, to: str, subject: str, body: str) -> None: ...


class SmtpMailer:
    def __init__(self, settings: Settings) -> None:
        if not settings.smtp_host or not settings.smtp_from:
            raise ValueError("SMTP host and sender address are required")
        self._host = settings.smtp_host
        self._port = settings.smtp_port
        self._security = settings.smtp_security
        self._username = settings.smtp_username
        self._password = (
            settings.smtp_password_file.read_text().strip() if settings.smtp_password_file else None
        )
        self._sender = settings.smtp_from
        self._timeout = settings.smtp_timeout_seconds

    def send(self, to: str, subject: str, body: str) -> None:
        message = EmailMessage()
        message["From"] = self._sender
        message["To"] = to
        message["Subject"] = subject
        message.set_content(body)
        context = ssl.create_default_context()
        try:
            if self._security == "ssl":
                with smtplib.SMTP_SSL(
                    self._host, self._port, timeout=self._timeout, context=context
                ) as smtp:
                    self._deliver(smtp, message)
            else:
                with smtplib.SMTP(self._host, self._port, timeout=self._timeout) as smtp:
                    smtp.starttls(context=context)
                    self._deliver(smtp, message)
        except (smtplib.SMTPException, OSError) as exc:
            raise MailError(type(exc).__name__) from None

    def _deliver(self, smtp: smtplib.SMTP, message: EmailMessage) -> None:
        if self._username and self._password:
            smtp.login(self._username, self._password)
        smtp.send_message(message)


def build_mailer(settings: Settings) -> Mailer | None:
    """None when no SMTP server is configured: features that need email then say they are off."""
    if not settings.smtp_host or not settings.smtp_from:
        return None
    return SmtpMailer(settings)
