"""Password reset by a code emailed to the account's own address (ADR-030)."""

import re
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any, ClassVar, Self

import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.ratelimit import RateLimiter
from app.core.security import UNUSABLE_PASSWORD
from app.db.models import AuditEvent, PasswordReset, User
from app.services import mailer as mailer_module
from app.services.mailer import MailError, SmtpMailer, build_mailer
from app.services.password_reset import PasswordResetService

from .conftest import PASSWORD, Family, unique_email

REQUEST = "/api/v1/auth/password-reset/request"
VERIFY = "/api/v1/auth/password-reset/verify"
COMPLETE = "/api/v1/auth/password-reset/complete"
NEW_PASSWORD = "a brand new long passphrase"
CODE_RE = re.compile(r"\b([A-Z2-9]{3}-[A-Z2-9]{3}-[A-Z2-9]{3})\b")


class FakeMailer:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []
        self.fail = False

    def send(self, to: str, subject: str, body: str) -> None:
        if self.fail:
            raise MailError("SMTPServerDisconnected")
        self.sent.append((to, subject, body))

    def codes_for(self, to: str) -> list[str]:
        return [m.group(1) for t, _, b in self.sent if t == to for m in [CODE_RE.search(b)] if m]


@pytest.fixture
def mail(app: FastAPI, settings: Settings) -> Iterator[FakeMailer]:
    fake = FakeMailer()
    original = app.state.password_reset
    quick = settings.model_copy(update={"password_reset_min_response_ms": 0})
    app.state.password_reset = PasswordResetService(
        quick, settings.hmac_key_file.read_bytes(), fake
    )
    yield fake
    app.state.password_reset = original


def fresh(client: Any) -> None:
    client.app.state.limiter = RateLimiter()


def request_code(fam: Family, email: str | None = None):  # type: ignore[no-untyped-def]
    fresh(fam.client)
    return fam.client.post(REQUEST, json={"email": email or fam.email})


def verify(fam: Family, code: str, email: str | None = None):  # type: ignore[no-untyped-def]
    fresh(fam.client)
    return fam.client.post(VERIFY, json={"email": email or fam.email, "code": code})


def complete(fam: Family, token: str, password: str = NEW_PASSWORD):  # type: ignore[no-untyped-def]
    fresh(fam.client)
    return fam.client.post(COMPLETE, json={"reset_token": token, "new_password": password})


def login(fam: Family, password: str, email: str | None = None):  # type: ignore[no-untyped-def]
    fresh(fam.client)
    return fam.client.post(
        "/api/v1/auth/session", json={"email": email or fam.email, "password": password}
    )


def latest_code(mail: FakeMailer, fam: Family) -> str:
    codes = mail.codes_for(fam.email)
    assert codes, "no code was emailed"
    return codes[-1]


def full_reset(fam: Family, mail: FakeMailer, password: str = NEW_PASSWORD) -> None:
    assert request_code(fam).status_code == 202
    token = verify(fam, latest_code(mail, fam)).json()["reset_token"]
    assert complete(fam, token, password).status_code == 204


def test_off_until_smtp_is_configured(make_family) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    resp = request_code(fam)
    assert resp.status_code == 503
    assert (
        resp.json()["error"]["message"] == "Password reset by email is not set up on this server."
    )
    assert verify(fam, "ABC-DEF-GHJ").status_code == 503
    assert complete(fam, "x" * 40).status_code == 503


def test_full_flow_resets_the_password_and_signs_out_everywhere(make_family, mail) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    resp = request_code(fam)
    assert resp.status_code == 202
    assert resp.json() == {"status": "sent_if_account_exists", "code_expires_in": 900}
    assert [to for to, _, _ in mail.sent] == [fam.email]  # only ever the account's own address
    code = latest_code(mail, fam)

    # Lower case and no dashes are accepted.
    verified = verify(fam, code.replace("-", "").lower())
    assert verified.status_code == 200, verified.text
    assert set(verified.json()) == {"reset_token", "expires_in"}
    assert verified.json()["expires_in"] == 600

    assert complete(fam, verified.json()["reset_token"]).status_code == 204
    assert login(fam, PASSWORD).status_code == 401
    assert login(fam, NEW_PASSWORD).status_code == 200
    # The session that existed before the reset is over.
    fresh(fam.client)
    refreshed = fam.client.post(
        "/api/v1/auth/session/refresh", headers={"Authorization": f"Bearer {fam.refresh}"}
    )
    assert refreshed.status_code == 401
    assert mail.sent[-1][0] == fam.email
    assert mail.sent[-1][1] == "Your Piko password was changed"


def test_unknown_email_gets_the_same_answer_and_no_mail(make_family, mail) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    known = request_code(fam)
    unknown = request_code(fam, unique_email("nobody"))
    assert unknown.status_code == known.status_code == 202
    assert unknown.json() == known.json()
    assert [to for to, _, _ in mail.sent] == [fam.email]


def test_identities_that_cannot_log_in_get_no_code(make_family, mail, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    kid = User(email=unique_email("kid"), password_hash=UNUSABLE_PASSWORD)
    db.add(kid)
    db.commit()
    assert request_code(fam, kid.email).status_code == 202
    assert mail.sent == []


def test_a_code_is_locked_after_five_wrong_tries(make_family, mail) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    request_code(fam)
    code = latest_code(mail, fam)
    wrong = "ZZZ-ZZZ-ZZZ" if code != "ZZZ-ZZZ-ZZZ" else "YYY-YYY-YYY"
    for _ in range(5):
        resp = verify(fam, wrong)
        assert resp.status_code == 401
        assert (
            resp.json()["error"]["message"]
            == "That code is wrong or has expired. Ask for a new code."
        )
    assert verify(fam, code).status_code == 401  # the right code no longer works


def test_an_expired_code_is_refused(make_family, mail, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    request_code(fam)
    db.execute(
        update(PasswordReset)
        .where(PasswordReset.user_id == fam.user_id)
        .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    )
    db.commit()
    assert verify(fam, latest_code(mail, fam)).status_code == 401


def test_a_new_request_replaces_the_old_code(make_family, mail) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    request_code(fam)
    first = latest_code(mail, fam)
    request_code(fam)
    second = latest_code(mail, fam)
    if first != second:
        assert verify(fam, first).status_code == 401
    assert verify(fam, second).status_code == 200


def test_a_code_works_only_for_its_own_account(make_family, mail) -> None:  # type: ignore[no-untyped-def]
    alice: Family = make_family()
    bob: Family = make_family()
    request_code(alice)
    request_code(bob)
    alice_code = latest_code(mail, alice)
    # Bob has an open code too, but Alice's code is useless against Bob's address.
    assert verify(bob, alice_code).status_code == 401
    assert login(bob, PASSWORD).status_code == 200


def test_reset_token_is_single_use_and_expires(make_family, mail, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    request_code(fam)
    token = verify(fam, latest_code(mail, fam)).json()["reset_token"]
    assert complete(fam, token).status_code == 204
    assert complete(fam, token, "yet another long passphrase").status_code == 401

    request_code(fam)
    token = verify(fam, latest_code(mail, fam)).json()["reset_token"]
    db.execute(
        update(PasswordReset)
        .where(PasswordReset.user_id == fam.user_id, PasswordReset.status == "verified")
        .values(token_expires_at=datetime.now(UTC) - timedelta(seconds=1))
    )
    db.commit()
    assert complete(fam, token).status_code == 401
    assert complete(fam, "not-a-real-reset-token-at-all").status_code == 401


def test_a_verified_code_cannot_be_used_twice(make_family, mail) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    request_code(fam)
    code = latest_code(mail, fam)
    assert verify(fam, code).status_code == 200
    assert verify(fam, code).status_code == 401


def test_at_most_three_codes_an_hour_per_account(make_family, mail) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    for _ in range(4):
        assert request_code(fam).status_code == 202
    assert len(mail.codes_for(fam.email)) == 3


def test_requests_are_rate_limited_per_address(make_family, mail) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    fresh(fam.client)
    statuses = [
        fam.client.post(REQUEST, json={"email": unique_email("x")}).status_code for _ in range(6)
    ]
    assert statuses == [202] * 5 + [429]


def test_short_new_password_is_refused(make_family, mail) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    request_code(fam)
    token = verify(fam, latest_code(mail, fam)).json()["reset_token"]
    assert complete(fam, token, "short").status_code == 400
    assert complete(fam, token, "é" * 40).status_code == 400  # over 72 bytes
    assert complete(fam, token).status_code == 204  # the token was not used up by the refusals


def test_code_and_token_are_stored_only_as_digests(make_family, mail, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    request_code(fam)
    code = latest_code(mail, fam)
    token = verify(fam, code).json()["reset_token"]
    row = db.scalar(select(PasswordReset).where(PasswordReset.user_id == fam.user_id))
    assert row is not None
    stored = " ".join(str(v) for v in vars(row).values())
    for secret in (code, code.replace("-", ""), token):
        assert secret not in stored
    audit_text = " ".join(
        str(a.meta) + str(a.reason)
        for a in db.scalars(select(AuditEvent).where(AuditEvent.actor_user_id == fam.user_id))
    )
    for secret in (code, code.replace("-", ""), token, NEW_PASSWORD):
        assert secret not in audit_text


def test_a_failed_send_still_answers_the_same_and_voids_the_code(
    make_family, mail, db: Session
) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    mail.fail = True
    resp = request_code(fam)
    assert resp.status_code == 202
    db.expire_all()
    rows = db.scalars(select(PasswordReset).where(PasswordReset.user_id == fam.user_id)).all()
    assert [r.status for r in rows] == ["revoked"]


def test_a_completed_reset_lifts_a_login_lockout(make_family, mail) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    for _ in range(10):
        login(fam, "wrong password guess")
    assert login(fam, PASSWORD).status_code == 429
    full_reset(fam, mail)
    assert login(fam, NEW_PASSWORD).status_code == 200


def test_the_answer_takes_a_minimum_time(make_family, settings: Settings, app: FastAPI) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    slow = settings.model_copy(update={"password_reset_min_response_ms": 300})
    original = app.state.password_reset
    app.state.password_reset = PasswordResetService(
        slow, settings.hmac_key_file.read_bytes(), FakeMailer()
    )
    try:
        started = time.monotonic()
        assert request_code(fam, unique_email("nobody")).status_code == 202
        assert time.monotonic() - started >= 0.3
    finally:
        app.state.password_reset = original


def test_audit_records_each_step(make_family, mail, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    full_reset(fam, mail)
    actions = [
        a.action
        for a in db.scalars(
            select(AuditEvent)
            .where(AuditEvent.actor_user_id == fam.user_id, AuditEvent.outcome == "success")
            .order_by(AuditEvent.created_at)
        )
    ]
    assert actions[-3:] == [
        "password_reset_requested",
        "password_reset_verified",
        "password_reset_completed",
    ]


# ---- the SMTP mailer itself (no network) ----
class FakeSmtp:
    instances: ClassVar[list["FakeSmtp"]] = []

    def __init__(self, host: str, port: int, timeout: int, context: Any = None) -> None:
        self.host, self.port, self.calls = host, port, []  # type: ignore[var-annotated]
        self.messages: list[EmailMessage] = []
        FakeSmtp.instances.append(self)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.calls.append("quit")

    def starttls(self, context: Any) -> None:
        self.calls.append("starttls")

    def login(self, user: str, password: str) -> None:
        self.calls.append(f"login:{user}:{password}")

    def send_message(self, message: EmailMessage) -> None:
        self.messages.append(message)


def smtp_settings(settings: Settings, tmp_path: Any, **extra: object) -> Settings:
    secret = tmp_path / "smtp_password"
    secret.write_text("s3cret-for-test\n")
    values: dict[str, object] = {
        "smtp_host": "smtp.example.invalid",
        "smtp_from": "Piko <no-reply@example.invalid>",
        "smtp_username": "piko",
        "smtp_password_file": secret,
    }
    values.update(extra)
    return settings.model_copy(update=values)


def test_build_mailer_is_off_without_host_and_sender(settings: Settings) -> None:
    assert build_mailer(settings) is None
    assert build_mailer(settings.model_copy(update={"smtp_host": "smtp.example.invalid"})) is None


def test_smtp_mailer_uses_starttls_and_logs_in(settings, tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    FakeSmtp.instances = []
    monkeypatch.setattr(mailer_module.smtplib, "SMTP", FakeSmtp)
    m = build_mailer(smtp_settings(settings, tmp_path))
    assert isinstance(m, SmtpMailer)
    m.send("someone@example.com", "Subject", "Body text")
    smtp = FakeSmtp.instances[0]
    assert (smtp.host, smtp.port) == ("smtp.example.invalid", 587)
    assert smtp.calls[:2] == ["starttls", "login:piko:s3cret-for-test"]
    assert smtp.messages[0]["To"] == "someone@example.com"
    assert smtp.messages[0]["From"] == "Piko <no-reply@example.invalid>"


def test_smtp_mailer_ssl_mode_and_failures_hide_details(settings, tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    FakeSmtp.instances = []
    monkeypatch.setattr(mailer_module.smtplib, "SMTP_SSL", FakeSmtp)
    m = SmtpMailer(smtp_settings(settings, tmp_path, smtp_security="ssl", smtp_port=465))
    m.send("someone@example.com", "S", "B")
    assert "starttls" not in FakeSmtp.instances[0].calls

    def boom(*a: object, **k: object) -> None:
        raise OSError("connection refused to smtp.example.invalid with s3cret-for-test")

    monkeypatch.setattr(mailer_module.smtplib, "SMTP_SSL", boom)
    with pytest.raises(MailError) as info:
        m.send("someone@example.com", "S", "B")
    assert str(info.value) == "OSError"


def test_header_injection_in_an_address_is_refused(settings, tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(mailer_module.smtplib, "SMTP", FakeSmtp)
    m = SmtpMailer(smtp_settings(settings, tmp_path))
    with pytest.raises(ValueError):
        m.send("a@example.com\nBcc: evil@example.com", "S", "B")
