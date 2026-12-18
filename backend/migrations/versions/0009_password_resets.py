"""Password reset by emailed code (ADR-030)

Revision ID: 0009
Revises: 0008
"""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

_ACTIONS_OLD = (
    "'login', 'logout', 'device_paired', 'device_revoked', 'member_invited', 'member_revoked', "
    "'location_accessed', 'sos_created', 'sos_resolved', 'credential_rotated', 'session_revoked', "
    "'settings_changed', 'member_joined', 'sos_acknowledged', "
    "'push_registered', 'push_revoked', 'message_read', "
    "'mcp_token_issued', 'mcp_token_revoked', 'mcp_tool_called', "
    "'share_created', 'share_revoked', 'share_signed_in'"
)
_NEW_ACTIONS = "'password_reset_requested', 'password_reset_verified', 'password_reset_completed'"
_ACTIONS_NEW = _ACTIONS_OLD + ", " + _NEW_ACTIONS


def _replace_check(expression: str) -> None:
    op.drop_constraint("audit_events_action_check", "audit_events", type_="check")
    op.create_check_constraint("audit_events_action_check", "audit_events", expression)


def upgrade() -> None:
    op.create_table(
        "password_resets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("reset_token_hash", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('pending', 'verified', 'used', 'revoked', 'locked')"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("reset_token_hash"),
    )
    op.create_index("ix_password_resets_user_created", "password_resets", ["user_id", "created_at"])
    _replace_check(f"action IN ({_ACTIONS_NEW})")


def downgrade() -> None:
    op.execute(f"DELETE FROM audit_events WHERE action IN ({_NEW_ACTIONS})")
    _replace_check(f"action IN ({_ACTIONS_OLD})")
    op.drop_index("ix_password_resets_user_created", table_name="password_resets")
    op.drop_table("password_resets")
