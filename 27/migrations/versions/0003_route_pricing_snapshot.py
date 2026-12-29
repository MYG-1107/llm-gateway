"""Persist the configured candidate prices used for routed requests.

Revision ID: 0003_route_pricing_snapshot
Revises: 0002_usage_budgets
"""

from alembic import op
import sqlalchemy as sa


revision = "0003_route_pricing_snapshot"
down_revision = "0002_usage_budgets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "usage_records",
        sa.Column("route_pricing_snapshot", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("usage_records", "route_pricing_snapshot")
