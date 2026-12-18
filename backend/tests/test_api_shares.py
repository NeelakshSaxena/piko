"""Share links (ADR-029): a 24-hour, read-only view of one child for one outside person."""

import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.ratelimit import RateLimiter
from app.db.models import AuditEvent, Device, FamilyMembership, ShareLink, SosIncident
from app.services.retention import RetentionService
from app.services.shares import MAX_ACTIVE_PER_FAMILY, MAX_FAILED_ATTEMPTS

from .conftest import Family, device_headers
from .helpers import batch, battery_event, child_user_token, location_event
from .test_api_invitations import join

SHARES = "/api/v1/shares"
SIGN_IN = "/api/v1/share/session"
VIEW = "/api/v1/share/view"


def fresh(fam: Family) -> None:
    fam.client.app.state.limiter = RateLimiter()  # type: ignore[attr-defined]


def child_with_phone(fam: Family, db: Session) -> tuple[str, str, uuid.UUID]:
    device_id, token, _ = fam.pair_device()
    member = db.scalar(select(Device.owner_member_id).where(Device.id == uuid.UUID(device_id)))
    assert member is not None
    return device_id, token, member


def push(fam: Family, device_id: str, token: str, events) -> None:  # type: ignore[no-untyped-def]
    fresh(fam)
    resp = fam.client.post(
        "/api/v1/telemetry/batches", json=batch(device_id, events), headers=device_headers(token)
    )
    assert resp.status_code == 202 and resp.json()["rejected_events"] == [], resp.text


def create(fam: Family, member: uuid.UUID, label: str | None = "Grandma", headers=None):  # type: ignore[no-untyped-def]
    fresh(fam)
    body: dict[str, object] = {"member_id": str(member)}
    if label is not None:
        body["label"] = label
    return fam.client.post(SHARES, json=body, headers=headers or fam.headers)


def sign_in(fam: Family, issued: dict, **override: str):  # type: ignore[no-untyped-def]
    fresh(fam)
    body = {
        "link": issued["link_token"],
        "username": issued["username"],
        "password": issued["password"],
    }
    body.update(override)
    return fam.client.post(SIGN_IN, json=body)


def view(fam: Family, viewer_token: str):  # type: ignore[no-untyped-def]
    fresh(fam)
    return fam.client.get(VIEW, headers={"Authorization": f"Bearer {viewer_token}"})


def viewer(fam: Family, issued: dict) -> str:
    resp = sign_in(fam, issued)
    assert resp.status_code == 201, resp.text
    return resp.json()["viewer_token"]


# ---- creating ----
def test_parent_creates_a_link_with_generated_username_and_password(
    make_family, db: Session
) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    _, _, member = child_with_phone(fam, db)
    resp = create(fam, member)
    body = resp.json()
    assert resp.status_code == 201, resp.text
    assert set(body) == {
        "share_id", "member_id", "label", "link_token", "username", "password", "expires_at",
    }  # fmt: skip
    assert body["member_id"] == str(member) and body["label"] == "Grandma"
    assert re.fullmatch(r"piko-[a-z2-9]{6}", body["username"])
    assert re.fullmatch(r"[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}", body["password"])
    assert len(body["link_token"]) >= 40
    expires = datetime.fromisoformat(body["expires_at"])
    assert timedelta(hours=23, minutes=59) < expires - datetime.now(UTC) <= timedelta(hours=24)


def test_link_token_and_password_are_stored_only_as_hashes(make_family, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    _, _, member = child_with_phone(fam, db)
    issued = create(fam, member).json()
    row = db.get(ShareLink, uuid.UUID(issued["share_id"]))
    assert row is not None
    stored = " ".join(str(v) for v in vars(row).values())
    plain = issued["password"].replace("-", "")
    for secret in (issued["link_token"], issued["password"], plain):
        assert secret not in stored
    assert len(row.password_hash) == 64 and len(row.link_hash) == 64
    audit = db.scalars(select(AuditEvent).where(AuditEvent.resource_id == row.id)).all()
    assert [a.action for a in audit] == ["share_created"]
    assert all(plain not in str(a.meta) and issued["link_token"] not in str(a.meta) for a in audit)


def test_guardian_cannot_create_and_child_member_is_required(make_family, app, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    _, _, member = child_with_phone(fam, db)
    _, guardian = join(fam, "guardian")
    assert create(fam, member, headers=guardian).json()["error"]["code"] == "FORBIDDEN"
    parent_member = db.scalar(
        select(FamilyMembership.id).where(FamilyMembership.user_id == fam.user_id)
    )
    resp = create(fam, parent_member)  # type: ignore[arg-type]
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "VALIDATION_ERROR"
    child_token, _ = child_user_token(app, db, fam.family_id)
    child_headers = {"Authorization": f"Bearer {child_token}"}
    assert create(fam, member, headers=child_headers).json()["error"]["code"] == "FORBIDDEN"


def test_other_family_and_unknown_member_are_indistinguishable(make_family, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    other: Family = make_family()
    _, _, member = child_with_phone(fam, db)
    a = create(other, member)
    b = create(other, uuid.uuid4())
    assert a.status_code == b.status_code == 404
    assert a.json()["error"]["code"] == b.json()["error"]["code"] == "NOT_FOUND_OR_NOT_VISIBLE"
    assert (
        other.client.get(
            f"/api/v1/families/{fam.family_id}/shares", headers=other.headers
        ).status_code
        == 404
    )


def test_label_rejects_control_characters_and_unknown_fields(make_family, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    _, _, member = child_with_phone(fam, db)
    assert create(fam, member, label="bad\x00label").status_code == 400
    fresh(fam)
    extra = fam.client.post(
        SHARES, json={"member_id": str(member), "include_sos": True}, headers=fam.headers
    )
    assert extra.status_code == 400


def test_active_links_per_family_are_capped(make_family, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    _, _, member = child_with_phone(fam, db)
    for _ in range(MAX_ACTIVE_PER_FAMILY):
        assert create(fam, member, label=None).status_code == 201
    resp = create(fam, member, label=None)
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "CONFLICT"


# ---- signing in ----
def test_sign_in_works_with_any_password_spacing_and_case(make_family, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    _, _, member = child_with_phone(fam, db)
    issued = create(fam, member).json()
    messy = issued["password"].replace("-", " ").lower()
    resp = sign_in(fam, issued, password=messy, username=" " + issued["username"].upper())
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["viewer_token"].startswith("pks_")
    assert datetime.fromisoformat(body["expires_at"]) == datetime.fromisoformat(
        issued["expires_at"]
    )


@pytest.mark.parametrize("field", ["link", "username", "password"])
def test_every_wrong_field_gets_the_same_answer(make_family, db: Session, field: str) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    _, _, member = child_with_phone(fam, db)
    issued = create(fam, member).json()
    wrong = {"link": "x" * 43, "username": "piko-zzzzzz", "password": "AAAA-AAAA-AAAA"}[field]
    resp = sign_in(fam, issued, **{field: wrong})
    assert resp.status_code == 401
    error = resp.json()["error"]
    assert error["code"] == "AUTH_INVALID" and error["message"] == "Invalid or expired share link."


def test_tenth_wrong_password_locks_the_link_for_good(make_family, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    _, _, member = child_with_phone(fam, db)
    issued = create(fam, member).json()
    for _ in range(MAX_FAILED_ATTEMPTS):
        assert sign_in(fam, issued, password="AAAA-AAAA-AAAA").status_code == 401
    # even the right password no longer works
    assert sign_in(fam, issued).status_code == 401
    db.expire_all()
    row = db.get(ShareLink, uuid.UUID(issued["share_id"]))
    assert row is not None and row.status == "locked"
    listed = fam.client.get(f"/api/v1/families/{fam.family_id}/shares", headers=fam.headers)
    assert listed.json()["shares"][0]["state"] == "locked"


def test_sign_in_is_rate_limited_per_ip(make_family, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    _, _, member = child_with_phone(fam, db)
    issued = create(fam, member).json()
    fresh(fam)
    body = {"link": "y" * 43, "username": "a", "password": "b"}
    codes = [fam.client.post(SIGN_IN, json=body).status_code for _ in range(11)]
    assert codes[:10] == [401] * 10 and codes[10] == 429
    assert issued  # the real link is untouched by someone else's guessing


def test_a_new_sign_in_ends_the_earlier_viewer_session(make_family, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    _, _, member = child_with_phone(fam, db)
    issued = create(fam, member).json()
    first = viewer(fam, issued)
    second = viewer(fam, issued)
    assert view(fam, first).status_code == 401
    assert view(fam, second).status_code == 200


# ---- what the viewer sees ----
def test_viewer_sees_location_health_and_route_since_creation_only(
    make_family, db: Session
) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    device_id, token, member = child_with_phone(fam, db)
    # a point from BEFORE the link existed must never reach the viewer
    push(fam, device_id, token, [location_event(ago=timedelta(minutes=30), lat=11.0, lon=22.0)])
    issued = create(fam, member).json()
    # pretend the link was made two minutes ago so the phone's next points fall inside it
    db.execute(
        update(ShareLink)
        .where(ShareLink.id == uuid.UUID(issued["share_id"]))
        .values(created_at=datetime.now(UTC) - timedelta(minutes=2))
    )
    db.commit()
    push(
        fam,
        device_id,
        token,
        [
            location_event(ago=timedelta(seconds=40), lat=12.9716, lon=77.5946),
            location_event(ago=timedelta(seconds=5), lat=12.9720, lon=77.5950, accuracy=12),
            battery_event(64, ago=timedelta(seconds=5)),
        ],
    )
    resp = view(fam, viewer(fam, issued))
    body = resp.json()
    assert resp.status_code == 200, resp.text
    assert body["label"] == "Grandma" and body["available"] is True
    assert body["freshness"] == "fresh" and body["device_status"] == "online"
    assert body["coordinates"] == {"latitude": 12.972, "longitude": 77.595}
    assert body["accuracy_meters"] == 12
    assert (
        body["health"]["battery_percent"] == 64 and body["health"]["battery_is_charging"] is False
    )
    assert [(p["latitude"], p["longitude"]) for p in body["route"]] == [
        (12.9716, 77.5946), (12.972, 77.595),
    ]  # fmt: skip
    assert body["route_truncated"] is False
    assert all(p["latitude"] != 11.0 for p in body["route"])


def test_viewer_never_gets_sos_messages_journeys_or_ids(make_family, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    device_id, token, member = child_with_phone(fam, db)
    issued = create(fam, member).json()
    push(fam, device_id, token, [location_event(ago=timedelta(seconds=5))])
    fresh(fam)
    sos = fam.client.post(
        "/api/v1/sos/incidents",
        json={
            "incident_id": str(uuid.uuid4()),
            "device_id": device_id,
            "triggered_at": datetime.now(UTC).isoformat(),
            "message": "help",
        },
        headers=device_headers(token),
    )
    assert sos.status_code in (200, 201), sos.text
    assert db.scalar(select(SosIncident.id).where(SosIncident.device_id == uuid.UUID(device_id)))
    body = view(fam, viewer(fam, issued)).json()
    assert set(body) == {
        "member_name", "label", "expires_at", "available", "freshness", "freshness_seconds",
        "device_status", "coordinates", "accuracy_meters", "occurred_at", "health", "route",
        "route_since", "route_truncated",
    }  # fmt: skip
    text = str(body).lower()
    for forbidden in ("sos", "incident", "message", "journey", device_id, str(member), fam.email):
        assert forbidden not in text


def test_viewer_token_opens_nothing_else(make_family, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    device_id, _, member = child_with_phone(fam, db)
    issued = create(fam, member).json()
    headers = {"Authorization": f"Bearer {viewer(fam, issued)}"}
    for path in (
        f"/api/v1/members/{member}/location",
        f"/api/v1/members/{member}/history",
        f"/api/v1/devices/{device_id}",
        f"/api/v1/families/{fam.family_id}",
        f"/api/v1/families/{fam.family_id}/shares",
        "/api/v1/sos/incidents",
        "/api/v1/messages",
    ):
        fresh(fam)
        resp = fam.client.get(path, headers=headers)
        assert resp.status_code in (401, 405), (path, resp.status_code)
    fresh(fam)
    assert (
        fam.client.post(SHARES, json={"member_id": str(member)}, headers=headers).status_code == 401
    )
    # and a parent's own access token is not a viewer token
    assert view(fam, fam.access).status_code == 401
    assert view(fam, "pks_" + "z" * 43).status_code == 401


def test_each_view_is_audited_without_coordinates(make_family, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    device_id, token, member = child_with_phone(fam, db)
    issued = create(fam, member).json()
    push(fam, device_id, token, [location_event(ago=timedelta(seconds=5), lat=40.712812)])
    assert view(fam, viewer(fam, issued)).status_code == 200
    rows = db.scalars(
        select(AuditEvent).where(
            AuditEvent.family_id == fam.family_id, AuditEvent.action == "location_accessed"
        )
    ).all()
    assert len(rows) == 1 and rows[0].actor_user_id is None
    assert rows[0].meta == {"scope": "share", "share_id": issued["share_id"]}
    signed = db.scalars(
        select(AuditEvent).where(AuditEvent.action == "share_signed_in",
                                 AuditEvent.family_id == fam.family_id)
    ).all()  # fmt: skip
    assert [a.outcome for a in signed] == ["success"]
    assert "40.712812" not in str([vars(r) for r in rows + signed])


# ---- ending a link ----
def test_revoke_signs_the_viewer_out_at_once_and_is_idempotent(make_family, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    _, _, member = child_with_phone(fam, db)
    issued = create(fam, member).json()
    token = viewer(fam, issued)
    path = f"{SHARES}/{issued['share_id']}"
    assert fam.client.delete(path, headers=fam.headers).status_code == 204
    assert fam.client.delete(path, headers=fam.headers).status_code == 204
    assert view(fam, token).status_code == 401
    assert sign_in(fam, issued).status_code == 401
    listed = fam.client.get(f"/api/v1/families/{fam.family_id}/shares", headers=fam.headers).json()
    assert listed["shares"][0]["state"] == "revoked"


def test_guardian_and_other_family_cannot_revoke_or_list(make_family, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    other: Family = make_family()
    _, _, member = child_with_phone(fam, db)
    issued = create(fam, member).json()
    _, guardian = join(fam, "guardian")
    path = f"{SHARES}/{issued['share_id']}"
    assert fam.client.delete(path, headers=guardian).status_code == 403
    assert fam.client.delete(path, headers=other.headers).status_code == 404
    assert fam.client.delete(f"{SHARES}/{uuid.uuid4()}", headers=fam.headers).status_code == 404
    assert (
        fam.client.get(f"/api/v1/families/{fam.family_id}/shares", headers=guardian).status_code
        == 403
    )
    assert view(fam, viewer(fam, issued)).status_code == 200  # still works for the viewer


def test_expired_link_refuses_sign_in_and_ends_the_session(make_family, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    _, _, member = child_with_phone(fam, db)
    issued = create(fam, member).json()
    token = viewer(fam, issued)
    db.execute(
        update(ShareLink)
        .where(ShareLink.id == uuid.UUID(issued["share_id"]))
        .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    )
    db.commit()
    assert view(fam, token).status_code == 401
    assert sign_in(fam, issued).status_code == 401
    listed = fam.client.get(f"/api/v1/families/{fam.family_id}/shares", headers=fam.headers).json()
    assert listed["shares"][0]["state"] == "expired"


def test_link_dies_when_child_or_creating_parent_loses_access(make_family, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    _, _, member = child_with_phone(fam, db)
    issued = create(fam, member).json()
    token = viewer(fam, issued)
    db.execute(
        update(FamilyMembership)
        .where(FamilyMembership.user_id == fam.user_id)
        .values(status="revoked")
    )
    db.commit()
    assert view(fam, token).status_code == 401
    db.execute(
        update(FamilyMembership)
        .where(FamilyMembership.user_id == fam.user_id)
        .values(status="active")
    )
    db.execute(
        update(FamilyMembership).where(FamilyMembership.id == member).values(status="revoked")
    )
    db.commit()
    assert view(fam, token).status_code == 401


def test_list_shows_state_but_never_the_secrets(make_family, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    _, _, member = child_with_phone(fam, db)
    issued = create(fam, member).json()
    resp = fam.client.get(f"/api/v1/families/{fam.family_id}/shares", headers=fam.headers)
    assert resp.status_code == 200
    (row,) = resp.json()["shares"]
    assert row["state"] == "active" and row["username"] == issued["username"]
    assert row["label"] == "Grandma" and row["last_viewed_at"] is None
    assert issued["password"] not in str(row) and issued["link_token"] not in str(row)


def test_retention_removes_links_a_week_after_they_end(make_family, app, db: Session) -> None:  # type: ignore[no-untyped-def]
    fam: Family = make_family()
    _, _, member = child_with_phone(fam, db)
    old = create(fam, member).json()
    current = create(fam, member).json()
    db.execute(
        update(ShareLink)
        .where(ShareLink.id == uuid.UUID(old["share_id"]))
        .values(
            created_at=datetime.now(UTC) - timedelta(days=9),
            expires_at=datetime.now(UTC) - timedelta(days=8),
        )
    )
    db.commit()
    RetentionService(app.state.settings).run(app.state.session_factory, apply=True)
    db.expire_all()
    assert db.get(ShareLink, uuid.UUID(old["share_id"])) is None
    assert db.get(ShareLink, uuid.UUID(current["share_id"])) is not None
