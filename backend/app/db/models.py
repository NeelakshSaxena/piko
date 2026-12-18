"""ORM models. Status/role vocabularies are VARCHAR + CHECK (cheap to evolve, unlike PG enums).

Deviations from docs/DATA_MODEL.md are recorded in docs/DECISIONS.md (ADR-007..ADR-011).
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

TS = DateTime(timezone=True)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint(_in("status", ("active", "suspended", "deleted"))),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(255), unique=True)  # stored lower-case
    password_hash: Mapped[str] = mapped_column(String(255))  # bcrypt, or "!" = cannot log in
    full_name: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(16), default="active", server_default="active")
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(TS, server_default=func.now(), onupdate=func.now())
    deleted_at: Mapped[datetime | None] = mapped_column(TS)


class Family(Base):
    __tablename__ = "families"
    __table_args__ = (
        CheckConstraint(_in("status", ("active", "archived"))),
        CheckConstraint("retention_days BETWEEN 1 AND 365"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255))
    retention_days: Mapped[int] = mapped_column(Integer, default=30, server_default="30")
    status: Mapped[str] = mapped_column(String(16), default="active", server_default="active")
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(TS, server_default=func.now(), onupdate=func.now())


class FamilyMembership(Base):
    __tablename__ = "family_memberships"
    __table_args__ = (
        UniqueConstraint("family_id", "user_id"),
        CheckConstraint(_in("role", ("parent", "family_admin", "guardian", "child"))),
        CheckConstraint(_in("status", ("active", "pending", "revoked"))),
        Index("ix_memberships_user_active", "user_id", postgresql_where=text("status = 'active'")),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    family_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("families.id"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    role: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="active", server_default="active")
    joined_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    invited_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    invited_at: Mapped[datetime | None] = mapped_column(TS)
    revoked_at: Mapped[datetime | None] = mapped_column(TS)
    revoked_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))


class Device(Base):
    __tablename__ = "devices"
    __table_args__ = (
        CheckConstraint(_in("status", ("active", "inactive", "revoked"))),
        Index("ix_devices_family", "family_id"),
        Index("ix_devices_owner", "owner_member_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    family_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("families.id"))
    owner_member_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("family_memberships.id"))
    name: Mapped[str] = mapped_column(String(255))
    device_model: Mapped[str | None] = mapped_column(String(255))
    android_version: Mapped[str | None] = mapped_column(String(255))
    app_version: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(16), default="active", server_default="active")
    paired_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    last_activity_at: Mapped[datetime | None] = mapped_column(TS)
    revoked_at: Mapped[datetime | None] = mapped_column(TS)
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())


class DeviceCredential(Base):
    """Opaque bearer token; only its SHA-256 is stored (ADR-007)."""

    __tablename__ = "device_credentials"
    __table_args__ = (CheckConstraint(_in("status", ("active", "revoked"))),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    device_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("devices.id"), unique=True)
    family_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("families.id"))
    credential_hash: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(16), default="active", server_default="active")
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    rotated_at: Mapped[datetime | None] = mapped_column(TS)
    revoked_at: Mapped[datetime | None] = mapped_column(TS)


class PairingInvitation(Base):
    __tablename__ = "pairing_invitations"
    __table_args__ = (
        CheckConstraint(_in("status", ("pending", "used", "expired", "revoked"))),
        Index(
            "ix_pairing_family_creator_pending",
            "family_id",
            "created_by_user_id",
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    family_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("families.id"))
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    pairing_code_hash: Mapped[str] = mapped_column(String(64), unique=True)  # keyed HMAC
    used_by_member_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("family_memberships.id"))
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(TS)
    used_at: Mapped[datetime | None] = mapped_column(TS)


class MemberInvitation(Base):
    """Single-use invite code for a new adult member (ADR-017). Only a keyed HMAC is stored."""

    __tablename__ = "member_invitations"
    __table_args__ = (
        CheckConstraint(_in("status", ("pending", "used", "expired", "revoked"))),
        CheckConstraint(_in("role", ("parent", "family_admin", "guardian"))),
        Index(
            "ix_invitations_family_email_pending",
            "family_id",
            "invitee_email",
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    family_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("families.id"))
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    invitee_email: Mapped[str] = mapped_column(String(255))  # normalised, lower-case
    role: Mapped[str] = mapped_column(String(16))
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)  # keyed HMAC
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(TS)
    used_at: Mapped[datetime | None] = mapped_column(TS)
    used_by_member_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("family_memberships.id"))


class RefreshSession(Base):
    __tablename__ = "refresh_sessions"
    __table_args__ = (Index("ix_sessions_user", "user_id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    family_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("families.id"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    device_fingerprint: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(TS)
    revoked_at: Mapped[datetime | None] = mapped_column(TS)
    last_used_at: Mapped[datetime | None] = mapped_column(TS)


class PasswordReset(Base):
    """A password-reset code sent to the account's own email (ADR-030).

    Only a keyed HMAC of the code is stored. A correct code is exchanged once for a short-lived reset
    token (stored as SHA-256), which sets the new password. A new request supersedes older ones."""

    __tablename__ = "password_resets"
    __table_args__ = (
        CheckConstraint(_in("status", ("pending", "verified", "used", "revoked", "locked"))),
        Index("ix_password_resets_user_created", "user_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    code_hash: Mapped[str] = mapped_column(String(64))  # keyed HMAC, bound to the user
    reset_token_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(TS)
    verified_at: Mapped[datetime | None] = mapped_column(TS)
    token_expires_at: Mapped[datetime | None] = mapped_column(TS)
    used_at: Mapped[datetime | None] = mapped_column(TS)


AUDIT_ACTIONS = (
    "login", "logout", "device_paired", "device_revoked", "member_invited", "member_revoked",
    "location_accessed", "sos_created", "sos_resolved", "credential_rotated", "session_revoked",
    "settings_changed", "member_joined", "sos_acknowledged", "push_registered", "push_revoked",
    "message_read", "mcp_token_issued", "mcp_token_revoked", "mcp_tool_called",
    "share_created", "share_revoked", "share_signed_in",
    "password_reset_requested", "password_reset_verified", "password_reset_completed",
)  # fmt: skip
AUDIT_RESOURCES = ("user", "family", "device", "member", "incident", "share")


class AuditEvent(Base):
    """Metadata only. Never coordinates, message bodies, passwords, or tokens."""

    __tablename__ = "audit_events"
    __table_args__ = (
        CheckConstraint(_in("action", AUDIT_ACTIONS)),
        CheckConstraint(_in("resource_type", AUDIT_RESOURCES)),
        CheckConstraint(_in("outcome", ("success", "failure"))),
        Index("ix_audit_family_created", "family_id", "created_at"),
        Index(
            "ix_audit_login_failures",
            text("(meta->>'email_key')"),
            "created_at",
            postgresql_where=text("action = 'login' AND outcome = 'failure'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    family_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("families.id"))
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    actor_device_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("devices.id"))
    action: Mapped[str] = mapped_column(String(32))
    resource_type: Mapped[str] = mapped_column(String(16))
    resource_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    outcome: Mapped[str] = mapped_column(String(16), default="success", server_default="success")
    reason: Mapped[str | None] = mapped_column(Text)
    meta: Mapped[dict[str, Any] | None] = mapped_column("meta", JSONB)
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())


class TelemetryEvent(Base):
    """Append-only history. PK is (device_id, id) so one device's ids can never collide with,
    or reveal, another device's (ADR-010)."""

    __tablename__ = "telemetry_events"
    __table_args__ = (
        CheckConstraint(_in("event_type", ("location", "battery", "connectivity"))),
        CheckConstraint("sequence_number IS NULL OR sequence_number >= 0"),
        Index("ix_events_device_occurred", "device_id", text("occurred_at DESC")),
    )

    device_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("devices.id"), primary_key=True)
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)  # device-generated, stable
    family_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("families.id"))
    batch_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    sequence_number: Mapped[int | None] = mapped_column(BigInteger)
    event_type: Mapped[str] = mapped_column(String(16))
    occurred_at: Mapped[datetime] = mapped_column(TS)
    received_at: Mapped[datetime] = mapped_column(TS)
    schema_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    data: Mapped[dict[str, Any]] = mapped_column(JSONB)


class DeviceLatestState(Base):
    """Derived snapshot. Each group advances only for a strictly newer occurred_at (ADR-011).
    Never used for authorization."""

    __tablename__ = "device_latest_state"
    device_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("devices.id"), primary_key=True)
    family_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("families.id"))
    location_latitude: Mapped[Decimal | None] = mapped_column(Numeric(10, 7))
    location_longitude: Mapped[Decimal | None] = mapped_column(Numeric(10, 7))
    location_accuracy_meters: Mapped[float | None] = mapped_column(Numeric(8, 2))
    location_occurred_at: Mapped[datetime | None] = mapped_column(TS)
    location_received_at: Mapped[datetime | None] = mapped_column(TS)
    battery_percent: Mapped[int | None] = mapped_column(Integer)
    battery_is_charging: Mapped[bool | None] = mapped_column()
    battery_updated_at: Mapped[datetime | None] = mapped_column(TS)
    connectivity_network_type: Mapped[str | None] = mapped_column(String(32))
    connectivity_updated_at: Mapped[datetime | None] = mapped_column(TS)
    updated_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())


class SosIncident(Base):
    """One SOS. The id is generated by the device before anything is sent, so a retry or replay
    maps to the same row (ADR-022). Never deleted. `received_at` is the moment the server durably
    accepted it; `triggered_at` is the device's claim of when the button was pressed."""

    __tablename__ = "sos_incidents"
    __table_args__ = (
        CheckConstraint(_in("status", ("open", "acknowledged", "resolved"))),
        Index("ix_sos_family_received", "family_id", text("received_at DESC")),
        Index("ix_sos_device", "device_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    family_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("families.id"))
    device_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("devices.id"))
    status: Mapped[str] = mapped_column(String(16), default="open", server_default="open")
    message: Mapped[str | None] = mapped_column(String(280))
    triggered_at: Mapped[datetime] = mapped_column(TS)
    received_at: Mapped[datetime] = mapped_column(TS)
    location_latitude: Mapped[Decimal | None] = mapped_column(Numeric(10, 7))
    location_longitude: Mapped[Decimal | None] = mapped_column(Numeric(10, 7))
    location_accuracy_meters: Mapped[float | None] = mapped_column(Numeric(8, 2))
    location_captured_at: Mapped[datetime | None] = mapped_column(TS)
    location_is_latest_known: Mapped[bool] = mapped_column(default=False, server_default="false")
    acknowledged_at: Mapped[datetime | None] = mapped_column(TS)
    acknowledged_by_member_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("family_memberships.id")
    )
    resolved_at: Mapped[datetime | None] = mapped_column(TS)
    resolved_by_member_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("family_memberships.id")
    )
    parent_notes: Mapped[str | None] = mapped_column(String(500))


class Message(Base):
    """Text message in the conversation between a family's parents and one child device.
    Body is stored as plain text (ADR-022) and is never written to logs or audit rows."""

    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint(_in("sender", ("device", "parent"))),
        CheckConstraint(_in("status", ("delivered", "acknowledged"))),
        Index("ix_messages_device_received", "device_id", text("received_at DESC")),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)  # sender-generated
    family_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("families.id"))
    device_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("devices.id"))
    sender: Mapped[str] = mapped_column(String(16))
    sender_member_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("family_memberships.id"))
    body: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(16), default="delivered", server_default="delivered")
    sent_at: Mapped[datetime] = mapped_column(TS)
    received_at: Mapped[datetime] = mapped_column(TS)
    acknowledged_at: Mapped[datetime | None] = mapped_column(TS)
    acknowledged_by_member_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("family_memberships.id")
    )


class DevicePushToken(Base):
    """The FCM registration token of one paired device (ADR-023). Encrypted at rest; `token_hash` only
    detects a token that moved to another device. A token is a delivery address, never an identity."""

    __tablename__ = "device_push_tokens"
    __table_args__ = (CheckConstraint(_in("platform", ("fcm",))),)

    device_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("devices.id"), primary_key=True)
    family_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("families.id"))
    platform: Mapped[str] = mapped_column(String(8), default="fcm", server_default="fcm")
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    token_cipher: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())


class WebPushSubscription(Base):
    """A parent browser subscription (W3C Web Push). Endpoint and keys are encrypted at rest."""

    __tablename__ = "web_push_subscriptions"
    __table_args__ = (Index("ix_webpush_user", "user_id"), Index("ix_webpush_family", "family_id"))

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    family_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("families.id"))
    endpoint_hash: Mapped[str] = mapped_column(String(64), unique=True)
    secret_cipher: Mapped[str] = mapped_column(Text)  # endpoint + p256dh + auth, sealed together
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())


OUTBOX_STATUSES = ("pending", "accepted", "dead", "skipped", "expired")


class NotificationOutbox(Base):
    """Durable notification intent, committed in the same transaction as the event it announces.
    Holds ids and codes only: never message text, notes or coordinates. `accepted` means the push
    service took the message; it says nothing about display or reading."""

    __tablename__ = "notification_outbox"
    __table_args__ = (
        CheckConstraint(_in("status", OUTBOX_STATUSES)),
        CheckConstraint(_in("target_kind", ("device_token", "web_subscription"))),
        Index("ix_outbox_due", "next_attempt_at", postgresql_where=text("status = 'pending'")),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    family_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("families.id"))
    kind: Mapped[str] = mapped_column(String(24))  # sos_created | sos_update | message
    target_kind: Mapped[str] = mapped_column(String(16))
    target_id: Mapped[uuid.UUID] = mapped_column(Uuid)  # device id or subscription id
    subject_id: Mapped[uuid.UUID] = mapped_column(Uuid)  # incident or message id
    dedupe_key: Mapped[str] = mapped_column(String(160), unique=True)
    status: Mapped[str] = mapped_column(String(12), default="pending", server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(TS)
    expires_at: Mapped[datetime] = mapped_column(TS)
    last_error: Mapped[str | None] = mapped_column(String(48))
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    accepted_at: Mapped[datetime | None] = mapped_column(TS)


JOURNEY_MODES = ("FLIGHT", "TRAIN", "TAXI", "BIKE_TAXI", "METRO", "BUS", "WALKING", "OTHER")
JOURNEY_EVENT_TYPES = (
    "tracking_started",
    "tracking_paused",
    "tracking_resumed",
    "tracking_stopped",
    "arrival_detected",
    "arrival_confirmed",
    "observation",
    "network_restored",
    "journey_completed",
)


class Journey(Base):
    """A trip owned by ONE device (ADR-026). Families get no access through membership. A deleted
    journey keeps a tombstone (id, owner, deleted_at) so a late, older upload cannot bring it back."""

    __tablename__ = "journeys"
    __table_args__ = (
        CheckConstraint(_in("status", ("DRAFT", "PLANNED"))),
        Index("ix_journeys_device_updated", "device_id", text("updated_at DESC")),
        Index(
            "ix_journeys_device_deleted",
            "device_id",
            "deleted_at",
            postgresql_where=text("deleted_at IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)  # client-generated
    family_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("families.id"))
    device_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("devices.id"))
    title: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(TS)
    updated_at: Mapped[datetime] = mapped_column(
        TS
    )  # the owner's edit time; decides which write wins
    received_at: Mapped[datetime] = mapped_column(TS)
    deleted_at: Mapped[datetime | None] = mapped_column(TS)
    # Chosen by the owning phone, +1 per saved edit. A write applies only if it is strictly higher, so an
    # older request that arrives late can never replace newer state whatever either clock says.
    revision: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))


class LiveDataUsage(Base):
    """Provider calls made per UTC day, shared by every instance of the server (ADR-027: bounded spend)."""

    __tablename__ = "live_data_usage"

    provider: Mapped[str] = mapped_column(String(24), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    calls: Mapped[int] = mapped_column(Integer)


class JourneyLeg(Base):
    __tablename__ = "journey_legs"
    __table_args__ = (
        CheckConstraint(_in("mode", JOURNEY_MODES)),
        UniqueConstraint("journey_id", "sequence"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    journey_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("journeys.id", ondelete="CASCADE"))
    sequence: Mapped[int] = mapped_column(Integer)
    mode: Mapped[str] = mapped_column(String(16))
    service_number: Mapped[str | None] = mapped_column(String(80))
    origin: Mapped[str] = mapped_column(String(80))
    destination: Mapped[str] = mapped_column(String(80))
    departure_at: Mapped[datetime | None] = mapped_column(TS)
    departure_zone: Mapped[str | None] = mapped_column(String(64))
    arrival_at: Mapped[datetime | None] = mapped_column(TS)
    arrival_zone: Mapped[str | None] = mapped_column(String(64))


class JourneyEvent(Base):
    """Append-only record of something that happened on the owner's phone. Deduplicated on `id`."""

    __tablename__ = "journey_events"
    __table_args__ = (
        CheckConstraint(_in("event_type", JOURNEY_EVENT_TYPES)),
        Index("ix_journey_events_journey", "journey_id", "occurred_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)  # client-generated
    journey_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("journeys.id", ondelete="CASCADE"))
    device_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("devices.id"))
    event_type: Mapped[str] = mapped_column(String(32))
    occurred_at: Mapped[datetime] = mapped_column(TS)
    received_at: Mapped[datetime] = mapped_column(TS)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)


class ShareLink(Base):
    """A read-only, 24-hour view of ONE child's location, route and phone health for one outside person
    (ADR-029). The link token and the temporary password are stored only as keyed HMACs and the viewer
    session only as a SHA-256, so a database leak reveals none of them. Never shows SOS, messages or
    journeys."""

    __tablename__ = "share_links"
    __table_args__ = (
        CheckConstraint(_in("status", ("active", "revoked", "locked"))),
        CheckConstraint("failed_attempts >= 0"),
        Index("ix_share_links_family_created", "family_id", text("created_at DESC")),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    family_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("families.id"))
    member_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("family_memberships.id"))  # the child
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    label: Mapped[str | None] = mapped_column(String(60))  # who it is for, typed by the parent
    link_hash: Mapped[str] = mapped_column(String(64), unique=True)  # keyed HMAC of the URL token
    username: Mapped[str] = mapped_column(String(32))  # generated; not a secret on its own
    password_hash: Mapped[str] = mapped_column(String(64))  # keyed HMAC of the generated password
    viewer_session_hash: Mapped[str | None] = mapped_column(String(64), unique=True)  # SHA-256
    status: Mapped[str] = mapped_column(String(16), default="active", server_default="active")
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(TS)
    expires_at: Mapped[datetime] = mapped_column(TS)
    revoked_at: Mapped[datetime | None] = mapped_column(TS)
    last_viewed_at: Mapped[datetime | None] = mapped_column(TS)
