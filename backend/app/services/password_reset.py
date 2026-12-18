"""Self-service password reset by a code emailed to the account's own address (ADR-030).

1. request: a 9-symbol code is emailed to the address on the account. The answer is the same whether
   or not the address has an account, and takes a fixed minimum time.
2. verify: the email and the correct code are exchanged, once, for a short-lived reset token.
   A code allows a few wrong tries, then it is locked.
3. complete: the token sets the new password, ends every signed-in session of the account, and
   sends a "your password was changed" note.

Only keyed HMACs of codes and SHA-256 digests of tokens are stored. There is no path that resets a
password without the code sent to that account's email.
"""

import logging
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import ApiError
from app.core.security import (
    UNUSABLE_PASSWORD,
    format_pairing_code,
    hash_password,
    keyed_digest,
    new_pairing_code,
    normalize_pairing_code,
    sha256_hex,
)
from app.db.models import PasswordReset, RefreshSession, User
from app.services import audit
from app.services.bootstrap import normalize_email
from app.services.mailer import Mailer, MailError

log = logging.getLogger("piko.password_reset")

RESET_LABEL = "password-reset"
REQUEST_LOCK_LABEL = "password-reset-email"
OPEN_STATUSES = ("pending", "verified")
WRONG_CODE = "That code is wrong or has expired. Ask for a new code."
NOT_SET_UP = "Password reset by email is not set up on this server."


@dataclass(frozen=True)
class ResetToken:
    token: str
    expires_in: int


class PasswordResetService:
    def __init__(self, settings: Settings, hmac_key: bytes, mailer: Mailer | None) -> None:
        self._settings = settings
        self._hmac_key = hmac_key
        self._mailer = mailer

    @property
    def enabled(self) -> bool:
        return self._mailer is not None

    def _code_hash(self, user_id: object, canonical_code: str) -> str:
        return keyed_digest(self._hmac_key, RESET_LABEL, f"{user_id}:{canonical_code}")

    def _email_key(self, email: str) -> str:
        return keyed_digest(self._hmac_key, REQUEST_LOCK_LABEL, email)

    # ---- 1. request a code ----
    def request(self, db: Session, *, email: str, ip: str) -> None:
        if self._mailer is None:
            raise ApiError("SERVICE_UNAVAILABLE", NOT_SET_UP)
        try:
            email = normalize_email(email)
        except ValueError:
            raise ApiError("VALIDATION_ERROR", "Invalid email address.") from None
        started = time.monotonic()
        try:
            self._issue_and_send(db, email, ip)
        finally:
            floor = self._settings.password_reset_min_response_ms / 1000
            remaining = floor - (time.monotonic() - started)
            if remaining > 0:
                time.sleep(remaining)

    def _issue_and_send(self, db: Session, email: str, ip: str) -> None:
        assert self._mailer is not None
        now = datetime.now(UTC)
        email_key = self._email_key(email)
        # One request per address at a time, so parallel requests cannot overshoot the hourly cap.
        db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(email_key, 0))))
        user = db.scalar(select(User).where(User.email == email, User.status == "active"))
        if user is None or user.password_hash == UNUSABLE_PASSWORD:
            audit.record(
                db, action="password_reset_requested", resource_type="user", outcome="failure",
                reason="unknown_account", meta={"email_key": email_key, "ip": ip},
            )  # fmt: skip
            db.commit()
            return
        recent = db.scalar(
            select(func.count())
            .select_from(PasswordReset)
            .where(
                PasswordReset.user_id == user.id,
                PasswordReset.created_at > now - timedelta(hours=1),
            )
        )
        if (recent or 0) >= self._settings.password_reset_max_requests_per_hour:
            audit.record(
                db, action="password_reset_requested", resource_type="user", outcome="failure",
                actor_user_id=user.id, resource_id=user.id, reason="too_many_requests",
                meta={"ip": ip},
            )  # fmt: skip
            db.commit()
            return
        # A new code supersedes every earlier one.
        db.execute(
            update(PasswordReset)
            .where(PasswordReset.user_id == user.id, PasswordReset.status.in_(OPEN_STATUSES))
            .values(status="revoked")
        )
        code = new_pairing_code()
        reset = PasswordReset(
            user_id=user.id,
            code_hash=self._code_hash(user.id, code),
            expires_at=now + timedelta(seconds=self._settings.password_reset_code_ttl_seconds),
        )
        db.add(reset)
        audit.record(
            db, action="password_reset_requested", resource_type="user", actor_user_id=user.id,
            resource_id=user.id, meta={"ip": ip},
        )  # fmt: skip
        db.commit()  # releases the lock before the (slow) send
        minutes = self._settings.password_reset_code_ttl_seconds // 60
        try:
            self._mailer.send(
                user.email,
                "Your Piko password reset code",
                f"Your Piko password reset code is {format_pairing_code(code)}.\n\n"
                f"It works once and expires in {minutes} minutes.\n\n"
                "If you did not ask to reset your password, you can ignore this email. "
                "Your password stays the same, and nobody can change it without this code.\n",
            )
        except MailError as exc:
            log.error("password reset email failed (%s)", exc)
            reset.status = "revoked"
            audit.record(
                db, action="password_reset_requested", resource_type="user", outcome="failure",
                actor_user_id=user.id, resource_id=user.id, reason="email_send_failed",
            )  # fmt: skip
            db.commit()

    # ---- 2. verify the code ----
    def verify(self, db: Session, *, email: str, code: str, ip: str) -> ResetToken:
        if self._mailer is None:
            raise ApiError("SERVICE_UNAVAILABLE", NOT_SET_UP)
        try:
            email = normalize_email(email)
        except ValueError:
            raise ApiError("AUTH_INVALID", WRONG_CODE) from None
        now = datetime.now(UTC)
        db.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(self._email_key(email), 0)))
        )
        user = db.scalar(select(User).where(User.email == email, User.status == "active"))
        reset = None
        if user is not None:
            reset = db.scalar(
                select(PasswordReset)
                .where(PasswordReset.user_id == user.id, PasswordReset.status == "pending")
                .order_by(PasswordReset.created_at.desc())
                .limit(1)
                .with_for_update()
            )
        if user is None or reset is None or reset.expires_at <= now:
            db.rollback()
            raise ApiError("AUTH_INVALID", WRONG_CODE)
        canonical = normalize_pairing_code(code)
        ok = canonical is not None and secrets.compare_digest(
            reset.code_hash, self._code_hash(user.id, canonical)
        )
        if not ok:
            reset.attempts += 1
            if reset.attempts >= self._settings.password_reset_max_attempts:
                reset.status = "locked"
            audit.record(
                db, action="password_reset_verified", resource_type="user", outcome="failure",
                actor_user_id=user.id, resource_id=user.id, reason="wrong_code", meta={"ip": ip},
            )  # fmt: skip
            db.commit()
            raise ApiError("AUTH_INVALID", WRONG_CODE)
        token = secrets.token_urlsafe(32)
        ttl = self._settings.password_reset_token_ttl_seconds
        reset.status = "verified"
        reset.verified_at = now
        reset.reset_token_hash = sha256_hex(token)
        reset.token_expires_at = now + timedelta(seconds=ttl)
        audit.record(
            db, action="password_reset_verified", resource_type="user", actor_user_id=user.id,
            resource_id=user.id, meta={"ip": ip},
        )  # fmt: skip
        db.commit()
        return ResetToken(token=token, expires_in=ttl)

    # ---- 3. set the new password ----
    def complete(self, db: Session, *, reset_token: str, new_password: str, ip: str) -> None:
        if self._mailer is None:
            raise ApiError("SERVICE_UNAVAILABLE", NOT_SET_UP)
        now = datetime.now(UTC)
        row = db.execute(
            select(PasswordReset, User)
            .join(User, User.id == PasswordReset.user_id)
            .where(
                PasswordReset.reset_token_hash == sha256_hex(reset_token),
                PasswordReset.status == "verified",
                PasswordReset.token_expires_at > now,
                User.status == "active",
            )
            .with_for_update()
        ).first()
        if row is None:
            db.rollback()
            raise ApiError("AUTH_INVALID", "This reset has expired. Start again with a new code.")
        reset, user = row
        user.password_hash = hash_password(new_password, self._settings.bcrypt_rounds)
        reset.status = "used"
        reset.used_at = now
        db.execute(
            update(PasswordReset)
            .where(PasswordReset.user_id == user.id, PasswordReset.status.in_(OPEN_STATUSES))
            .values(status="revoked")
        )
        ended = len(
            db.execute(
                update(RefreshSession)
                .where(RefreshSession.user_id == user.id, RefreshSession.revoked_at.is_(None))
                .values(revoked_at=now)
                .returning(RefreshSession.id)
            ).all()
        )
        audit.record(
            db, action="password_reset_completed", resource_type="user", actor_user_id=user.id,
            resource_id=user.id, meta={"ip": ip, "sessions_ended": ended},
        )  # fmt: skip
        db.commit()
        try:
            self._mailer.send(
                user.email,
                "Your Piko password was changed",
                "The password for your Piko account was just changed with a reset code, and every "
                "device that was signed in has been signed out.\n\n"
                "If this was not you, reset your password again right away and check who can read "
                "your email.\n",
            )
        except MailError as exc:
            log.error("password changed notice failed (%s)", exc)
