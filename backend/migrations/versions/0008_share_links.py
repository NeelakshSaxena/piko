"""Share links: a 24-hour, read-only view of one child for one outside person (ADR-029)

Revision ID: 0008
Revises: 0007
"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

_ACTIONS_OLD = (
    "'login', 'logout', 'device_paired', 'device_revoked', 'member_invited', 'member_revoked', "
    "'location_accessed', 'sos_created', 'sos_resolved', 'credential_rotated', 'session_revoked', "
    "'settings_changed', 'member_joined', 'sos_acknowledged', "
    "'push_registered', 'push_revoked', 'message_read', "
    "'mcp_token_issued', 'mcp_token_revoked', 'mcp_tool_called'"
)
_ACTIONS_NEW = _ACTIONS_OLD + ", 'share_created', 'share_revoked', 'share_signed_in'"
_RESOURCES_OLD = "'user', 'family', 'device', 'member', 'incident'"
_RESOURCES_NEW = _RESOURCES_OLD + ", 'share'"


def _ts(name: str, nullable: bool = True) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _replace_checks(actions: str, resources: str) -> None:
    op.drop_constraint("audit_events_action_check", "audit_events", type_="check")
    op.create_check_constraint(
        "audit_events_action_check", "audit_events", f"action IN ({actions})"
    )
    op.drop_constraint("audit_events_resource_type_check", "audit_events", type_="check")
    op.create_check_constraint(
        "audit_events_resource_type_check", "audit_events", f"resource_type IN ({resources})"
    )


def upgrade() -> None:
    op.create_table(
        "share_links",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("family_id", sa.Uuid(), nullable=False),
        sa.Column("member_id", sa.Uuid(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("label", sa.String(length=60), nullable=True),
        sa.Column("link_hash", sa.String(length=64), nullable=False),
        sa.Column("username", sa.String(length=32), nullable=False),
        sa.Column("password_hash", sa.String(length=64), nullable=False),
        sa.Column("viewer_session_hash", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="active", nullable=False),
        sa.Column("failed_attempts", sa.Integer(), server_default="0", nullable=False),
        _ts("created_at", nullable=False),
        _ts("expires_at", nullable=False),
        _ts("revoked_at"),
        _ts("last_viewed_at"),
        sa.CheckConstraint("status IN ('active', 'revoked', 'locked')"),
        sa.CheckConstraint("failed_attempts >= 0"),
        sa.ForeignKeyConstraint(["family_id"], ["families.id"]),
        sa.ForeignKeyConstraint(["member_id"], ["family_memberships.id"]),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("link_hash"),
        sa.UniqueConstraint("viewer_session_hash"),
    )
    op.create_index(
        "ix_share_links_family_created", "share_links", ["family_id", sa.text("created_at DESC")]
    )
    _replace_checks(_ACTIONS_NEW, _RESOURCES_NEW)


def downgrade() -> None:
    op.execute(
        "DELETE FROM audit_events WHERE action IN "
        "('share_created', 'share_revoked', 'share_signed_in') OR resource_type = 'share'"
    )
    _replace_checks(_ACTIONS_OLD, _RESOURCES_OLD)
    op.drop_index("ix_share_links_family_created", table_name="share_links")
    op.drop_table("share_links")
