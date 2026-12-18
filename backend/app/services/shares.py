"""Share links: a 24-hour, read-only view of ONE child for ONE outside person (ADR-029).

A parent creates a link for a child. Piko generates a URL token, a username and a temporary
password; all three are shown to the parent once. The URL token and the password are stored only
as keyed HMACs, so a database leak reveals neither. The viewer signs in with all three and gets a
short-lived `pks_` viewer token (stored only as a SHA-256) that unlocks exactly one endpoint: the
child's latest location, phone health and the route since the link was created. Never SOS,
messages, journeys, other members or any write.

Every refusal at sign-in is the same AUTH_INVALID so the endpoint is not an oracle for links,
usernames or passwords. Wrong passwords are counted on the row itself (durable across serverless
instances, unlike the in-process rate limiter); the tenth locks the link for good.
"""

import hmac
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.core.security import PAIRING_ALPHABET, keyed_digest, sha256_hex
from app.db.models import Device, Family, FamilyMembership, ShareLink, TelemetryEvent, User
from app.services import audit
from app.services.authz import ADMIN_ROLES, issuer_is_authorised, require_family_role
from app.services.locations import LocationView, location_snapshot
from app.services.principals import UserPrincipal

SHARE_TTL = timedelta(hours=24)
LINK_LABEL = "share-link"
PASSWORD_LABEL = "share-password"
VIEWER_TOKEN_PREFIX = "pks_"
PASSWORD_LENGTH = 12  # 32-letter alphabet: 60 bits, and only 10 guesses before the link locks
MAX_FAILED_ATTEMPTS = 10
MAX_ACTIVE_PER_FAMILY = 20
ROUTE_POINT_LIMIT = 500
LIST_LIMIT = 50
_USERNAME_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
_PASSWORD_RE = re.compile(rf"^[{PAIRING_ALPHABET}]{{{PASSWORD_LENGTH}}}$")
_LINK_RE = re.compile(r"^[A-Za-z0-9_-]{20,100}$")

ShareState = Literal["active", "expired", "revoked", "locked"]


@dataclass(frozen=True)
class ShareIssued:
    share_id: uuid.UUID
    member_id: uuid.UUID
    label: str | None
    link_token: str
    username: str
    password: str
    expires_at: datetime


@dataclass(frozen=True)
class ShareSummary:
    share_id: uuid.UUID
    member_id: uuid.UUID
    member_name: str | None
    label: str | None
    username: str
    state: ShareState
    created_at: datetime
    expires_at: datetime
    last_viewed_at: datetime | None


@dataclass(frozen=True)
class ViewerSession:
    viewer_token: str
    expires_at: datetime


@dataclass(frozen=True)
class RoutePoint:
    latitude: float
    longitude: float
    occurred_at: datetime


@dataclass(frozen=True)
class ShareHealth:
    battery_percent: int | None
    battery_is_charging: bool | None
    battery_updated_at: datetime | None
    network_type: str | None
    network_updated_at: datetime | None


@dataclass(frozen=True)
class SharedView:
    member_name: str | None
    label: str | None
    expires_at: datetime
    location: LocationView
    health: ShareHealth
    route: list[RoutePoint]
    route_since: datetime
    route_truncated: bool


def format_share_password(raw: str) -> str:
    return "-".join(raw[i : i + 4] for i in range(0, len(raw), 4))


def normalize_share_password(raw: str) -> str | None:
    canonical = re.sub(r"[\s-]", "", raw).upper()
    return canonical if _PASSWORD_RE.match(canonical) else None


def _state(share: ShareLink, now: datetime) -> ShareState:
    if share.status == "revoked":
        return "revoked"
    if share.status == "locked":
        return "locked"
    return "expired" if share.expires_at <= now else "active"


class ShareService:
    def __init__(self, hmac_key: bytes) -> None:
        self._hmac_key = hmac_key

    def _link_hash(self, token: str) -> str:
        return keyed_digest(self._hmac_key, LINK_LABEL, token)

    def _password_hash(self, canonical: str) -> str:
        return keyed_digest(self._hmac_key, PASSWORD_LABEL, canonical)

    # ---- parent side ----------------------------------------------------------------------

    def create(
        self, db: Session, principal: UserPrincipal, member_id: uuid.UUID, label: str | None
    ) -> ShareIssued:
        member = db.get(FamilyMembership, member_id)
        if member is None:
            raise ApiError("NOT_FOUND_OR_NOT_VISIBLE")
        # Guardians may view but not share (ADMIN only); other families get 404.
        require_family_role(db, principal.user_id, member.family_id, ADMIN_ROLES)
        if member.status != "active":
            raise ApiError("NOT_FOUND_OR_NOT_VISIBLE")
        if member.role != "child":
            raise ApiError("VALIDATION_ERROR", "Only a child's location can be shared.")
        now = datetime.now(UTC)
        active = db.scalar(
            select(func.count())
            .select_from(ShareLink)
            .where(
                ShareLink.family_id == member.family_id,
                ShareLink.status == "active",
                ShareLink.expires_at > now,
            )
        )
        if (active or 0) >= MAX_ACTIVE_PER_FAMILY:
            raise ApiError("CONFLICT", "Too many active share links. Revoke one first.")
        for _ in range(5):
            link_token = secrets.token_urlsafe(32)
            password = "".join(secrets.choice(PAIRING_ALPHABET) for _ in range(PASSWORD_LENGTH))
            username = "piko-" + "".join(secrets.choice(_USERNAME_ALPHABET) for _ in range(6))
            share = ShareLink(
                family_id=member.family_id,
                member_id=member.id,
                created_by_user_id=principal.user_id,
                label=label or None,
                link_hash=self._link_hash(link_token),
                username=username,
                password_hash=self._password_hash(password),
                created_at=now,
                expires_at=now + SHARE_TTL,
            )
            try:
                with db.begin_nested():
                    db.add(share)
            except IntegrityError:  # astronomically unlikely hash collision: draw again
                continue
            audit.record(
                db, action="share_created", resource_type="share", family_id=member.family_id,
                actor_user_id=principal.user_id, resource_id=share.id,
                meta={"member_id": str(member.id)},
            )  # fmt: skip
            db.commit()
            return ShareIssued(
                share.id, member.id, share.label, link_token, username,
                format_share_password(password), share.expires_at,
            )  # fmt: skip
        raise ApiError("INTERNAL_ERROR")

    def list_for_family(
        self, db: Session, principal: UserPrincipal, family_id: uuid.UUID
    ) -> list[ShareSummary]:
        require_family_role(db, principal.user_id, family_id, ADMIN_ROLES)
        now = datetime.now(UTC)
        rows = db.execute(
            select(ShareLink, User.full_name)
            .join(FamilyMembership, FamilyMembership.id == ShareLink.member_id)
            .join(User, User.id == FamilyMembership.user_id)
            .where(ShareLink.family_id == family_id)
            .order_by(ShareLink.created_at.desc(), ShareLink.id)
            .limit(LIST_LIMIT)
        ).all()
        return [
            ShareSummary(
                share_id=s.id,
                member_id=s.member_id,
                member_name=name,
                label=s.label,
                username=s.username,
                state=_state(s, now),
                created_at=s.created_at,
                expires_at=s.expires_at,
                last_viewed_at=s.last_viewed_at,
            )
            for s, name in rows
        ]

    def revoke(self, db: Session, principal: UserPrincipal, share_id: uuid.UUID) -> None:
        share = db.scalar(select(ShareLink).where(ShareLink.id == share_id).with_for_update())
        if share is None:
            raise ApiError("NOT_FOUND_OR_NOT_VISIBLE")
        require_family_role(db, principal.user_id, share.family_id, ADMIN_ROLES)
        if share.status == "revoked":
            return  # idempotent
        share.status = "revoked"
        share.revoked_at = datetime.now(UTC)
        share.viewer_session_hash = None  # the viewer is signed out immediately
        audit.record(
            db, action="share_revoked", resource_type="share", family_id=share.family_id,
            actor_user_id=principal.user_id, resource_id=share.id,
        )  # fmt: skip
        db.commit()

    # ---- viewer side ----------------------------------------------------------------------

    def sign_in(
        self, db: Session, *, link: str, username: str, password: str, ip: str
    ) -> ViewerSession:
        now = datetime.now(UTC)
        share = (
            db.scalar(
                select(ShareLink)
                .where(ShareLink.link_hash == self._link_hash(link))
                .with_for_update()
            )
            if _LINK_RE.match(link)
            else None
        )
        reason = self._refusal(db, share, now)
        if reason is None:
            assert share is not None
            canonical = normalize_share_password(password)
            user_ok = hmac.compare_digest(username.strip().lower(), share.username)
            pass_ok = canonical is not None and hmac.compare_digest(
                self._password_hash(canonical), share.password_hash
            )
            if not (user_ok and pass_ok):
                reason = "bad_credentials"
                share.failed_attempts += 1
                if share.failed_attempts >= MAX_FAILED_ATTEMPTS:
                    share.status = "locked"
                    share.viewer_session_hash = None
                    reason = "locked_now"
        if reason is not None:
            audit.record(
                db, action="share_signed_in", resource_type="share", outcome="failure",
                family_id=share.family_id if share else None,
                resource_id=share.id if share else None, reason=reason, meta={"ip": ip},
            )  # fmt: skip
            db.commit()
            raise ApiError("AUTH_INVALID", "Invalid or expired share link.")
        assert share is not None
        viewer_token = VIEWER_TOKEN_PREFIX + secrets.token_urlsafe(32)
        # One viewer at a time: a new sign-in ends any earlier viewer session on this link.
        share.viewer_session_hash = sha256_hex(viewer_token)
        share.failed_attempts = 0
        audit.record(
            db, action="share_signed_in", resource_type="share", family_id=share.family_id,
            resource_id=share.id, meta={"ip": ip},
        )  # fmt: skip
        db.commit()
        return ViewerSession(viewer_token, share.expires_at)

    def view(self, db: Session, viewer_token: str) -> SharedView:
        now = datetime.now(UTC)
        share = (
            db.scalar(
                select(ShareLink).where(ShareLink.viewer_session_hash == sha256_hex(viewer_token))
            )
            if viewer_token.startswith(VIEWER_TOKEN_PREFIX)
            else None
        )
        if share is None or self._refusal(db, share, now) is not None:
            raise ApiError("AUTH_INVALID", "This share link has ended.")
        member_name = db.scalar(
            select(User.full_name)
            .join(FamilyMembership, FamilyMembership.user_id == User.id)
            .where(FamilyMembership.id == share.member_id)
        )
        location, state = location_snapshot(db, share.member_id, now)
        health = ShareHealth(
            battery_percent=state.battery_percent if state else None,
            battery_is_charging=state.battery_is_charging if state else None,
            battery_updated_at=state.battery_updated_at if state else None,
            network_type=state.connectivity_network_type if state else None,
            network_updated_at=state.connectivity_updated_at if state else None,
        )
        route, truncated = self._route(db, share)
        share.last_viewed_at = now
        # Metadata only: the audit row records that a share viewer read the location, never where.
        audit.record(
            db, action="location_accessed", resource_type="member", family_id=share.family_id,
            resource_id=share.member_id, meta={"scope": "share", "share_id": str(share.id)},
        )  # fmt: skip
        db.commit()
        return SharedView(
            member_name, share.label, share.expires_at, location, health, route,
            share.created_at, truncated,
        )  # fmt: skip

    @staticmethod
    def _route(db: Session, share: ShareLink) -> tuple[list[RoutePoint], bool]:
        """Location points since the link was created, oldest first. Only points recorded after
        creation are shared: the viewer never sees where the child was before the parent shared."""
        device_ids = select(Device.id).where(Device.owner_member_id == share.member_id)
        rows = list(
            db.scalars(
                select(TelemetryEvent)
                .where(
                    TelemetryEvent.device_id.in_(device_ids),
                    TelemetryEvent.family_id == share.family_id,
                    TelemetryEvent.event_type == "location",
                    TelemetryEvent.occurred_at >= share.created_at,
                    TelemetryEvent.occurred_at <= share.expires_at,
                )
                .order_by(TelemetryEvent.occurred_at.desc(), TelemetryEvent.id.desc())
                .limit(ROUTE_POINT_LIMIT + 1)
            )
        )
        truncated = len(rows) > ROUTE_POINT_LIMIT
        points = []
        for event in reversed(rows[:ROUTE_POINT_LIMIT]):
            lat, lon = event.data.get("latitude"), event.data.get("longitude")
            if isinstance(lat, int | float) and isinstance(lon, int | float):
                points.append(RoutePoint(float(lat), float(lon), event.occurred_at))
        return points, truncated

    @staticmethod
    def _refusal(db: Session, share: ShareLink | None, now: datetime) -> str | None:
        if share is None:
            return "invalid_link"
        if share.status != "active":
            return share.status  # "revoked" or "locked"
        if share.expires_at <= now:
            return "expired"
        member = db.get(FamilyMembership, share.member_id)
        if member is None or member.status != "active" or member.role != "child":
            return "member_gone"
        family = db.get(Family, share.family_id)
        if family is None or family.status != "active":
            return "family_gone"
        # Links die with their creator's authority, like invitation and pairing codes.
        if not issuer_is_authorised(db, share.family_id, share.created_by_user_id):
            return "issuer_not_authorised"
        return None
