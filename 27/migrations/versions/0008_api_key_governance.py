"""Add API-key scopes, per-key quotas, and audit events.

Revision ID: 0008_api_key_governance
Revises: 0007_model_usage_governance
"""
from alembic import op
import sqlalchemy as sa

revision="0008_api_key_governance"
down_revision="0007_model_usage_governance"
branch_labels=None
depends_on=None


def upgrade()->None:
    scopes='["chat:completions","chat:stream","chat:tools","chat:structured_outputs"]'
    op.add_column("api_keys",sa.Column("scopes",sa.JSON(),nullable=False,server_default=scopes))
    op.add_column("api_keys",sa.Column("requests_per_minute_limit",sa.Integer(),nullable=True))
    op.add_column("api_keys",sa.Column("tokens_per_minute_limit",sa.Integer(),nullable=True))
    op.create_table(
        "api_key_audit_events",
        sa.Column("id",sa.String(length=36),nullable=False),
        sa.Column("team_id",sa.String(length=36),nullable=False),
        sa.Column("api_key_id",sa.String(length=36),nullable=True),
        sa.Column("action",sa.String(length=32),nullable=False),
        sa.Column("actor",sa.String(length=80),nullable=False,server_default="admin_api_token"),
        sa.Column("details",sa.JSON(),nullable=False),
        sa.Column("created_at",sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["team_id"],["teams.id"],ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["api_key_id"],["api_keys.id"],ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_api_key_audit_events_team_created","api_key_audit_events",["team_id","created_at"])
    op.create_index("ix_api_key_audit_events_key_created","api_key_audit_events",["api_key_id","created_at"])


def downgrade()->None:
    op.drop_index("ix_api_key_audit_events_key_created",table_name="api_key_audit_events")
    op.drop_index("ix_api_key_audit_events_team_created",table_name="api_key_audit_events")
    op.drop_table("api_key_audit_events")
    op.drop_column("api_keys","tokens_per_minute_limit")
    op.drop_column("api_keys","requests_per_minute_limit")
    op.drop_column("api_keys","scopes")
