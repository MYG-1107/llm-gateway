"""Add per-team budgets, model prices, budget windows, and usage records.

Revision ID: 0002_usage_budgets
Revises: 0001_team_api_keys
"""

from alembic import op
import sqlalchemy as sa


revision = "0002_usage_budgets"
down_revision = "0001_team_api_keys"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "teams",
        sa.Column("daily_budget_usd", sa.Numeric(14, 6), nullable=True),
    )
    op.add_column(
        "teams",
        sa.Column("monthly_budget_usd", sa.Numeric(14, 6), nullable=True),
    )

    op.create_table(
        "model_pricing",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("provider", sa.String(length=24), nullable=False),
        sa.Column("model", sa.String(length=160), nullable=False),
        sa.Column("input_price_per_million_usd", sa.Numeric(18, 8), nullable=False),
        sa.Column("output_price_per_million_usd", sa.Numeric(18, 8), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "provider",
            "model",
            name="uq_model_pricing_provider_model",
        ),
    )

    op.create_table(
        "budget_windows",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "team_id",
            sa.String(length=36),
            sa.ForeignKey("teams.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("period_type", sa.String(length=12), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column(
            "reserved_amount_usd",
            sa.Numeric(18, 8),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "spent_amount_usd",
            sa.Numeric(18, 8),
            nullable=False,
            server_default="0",
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "team_id",
            "period_type",
            "period_start",
            name="uq_budget_window_team_period",
        ),
    )
    op.create_index(
        "ix_budget_windows_team_period",
        "budget_windows",
        ["team_id", "period_type", "period_start"],
        unique=False,
    )

    op.create_table(
        "usage_records",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("request_id", sa.String(length=36), nullable=False, unique=True),
        sa.Column(
            "team_id",
            sa.String(length=36),
            sa.ForeignKey("teams.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(length=24), nullable=False),
        sa.Column("model", sa.String(length=160), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("completion_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("input_price_per_million_usd", sa.Numeric(18, 8), nullable=False),
        sa.Column("output_price_per_million_usd", sa.Numeric(18, 8), nullable=False),
        sa.Column("reserved_cost_usd", sa.Numeric(18, 8), nullable=False),
        sa.Column(
            "actual_cost_usd",
            sa.Numeric(18, 8),
            nullable=False,
            server_default="0",
        ),
        sa.Column("daily_period_start", sa.Date(), nullable=False),
        sa.Column("monthly_period_start", sa.Date(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(length=80), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reservation_expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_usage_records_team_created",
        "usage_records",
        ["team_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_usage_records_provider_model",
        "usage_records",
        ["provider", "model"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_usage_records_provider_model", table_name="usage_records")
    op.drop_index("ix_usage_records_team_created", table_name="usage_records")
    op.drop_table("usage_records")
    op.drop_index("ix_budget_windows_team_period", table_name="budget_windows")
    op.drop_table("budget_windows")
    op.drop_table("model_pricing")
    op.drop_column("teams", "monthly_budget_usd")
    op.drop_column("teams", "daily_budget_usd")
