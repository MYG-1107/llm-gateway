"""Add team-scoped idempotency metadata to usage records.

Revision ID: 0004_chat_idempotency
Revises: 0003_route_pricing_snapshot
"""

from alembic import op
import sqlalchemy as sa


revision = "0004_chat_idempotency"
down_revision = "0003_route_pricing_snapshot"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "usage_records",
        sa.Column("idempotency_key_hash", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "usage_records",
        sa.Column("request_fingerprint", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "usage_records",
        sa.Column("idempotency_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "usage_records",
        sa.Column("response_payload", sa.JSON(), nullable=True),
    )
    op.create_index(
        "uq_usage_records_team_idempotency_key",
        "usage_records",
        ["team_id", "idempotency_key_hash"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index(
        "uq_usage_records_team_idempotency_key",
        table_name="usage_records",
    )
    op.drop_column("usage_records", "response_payload")
    op.drop_column("usage_records", "idempotency_expires_at")
    op.drop_column("usage_records", "request_fingerprint")
    op.drop_column("usage_records", "idempotency_key_hash")
