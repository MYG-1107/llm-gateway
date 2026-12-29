"""Add an explicit cache-hit marker to usage records.

Revision ID: 0005_response_cache_usage
Revises: 0004_chat_idempotency
"""

from alembic import op
import sqlalchemy as sa


revision = "0005_response_cache_usage"
down_revision = "0004_chat_idempotency"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "usage_records",
        sa.Column("cache_hit", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("usage_records", "cache_hit")
