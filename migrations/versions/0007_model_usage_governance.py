"""Add model capability policies and team usage governance.

Revision ID: 0007_model_usage_governance
Revises: 0006_team_provider_policy
"""

from alembic import op
import sqlalchemy as sa


revision = "0007_model_usage_governance"
down_revision = "0006_team_provider_policy"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("teams", sa.Column("max_prompt_tokens", sa.Integer(), nullable=True))
    op.add_column("teams", sa.Column("max_completion_tokens", sa.Integer(), nullable=True))
    op.add_column("teams", sa.Column("max_context_tokens", sa.Integer(), nullable=True))
    op.add_column(
        "teams",
        sa.Column("allow_streaming", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column(
        "teams",
        sa.Column("allow_tool_calling", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column(
        "teams",
        sa.Column(
            "allow_structured_outputs",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )
    op.add_column(
        "teams",
        sa.Column("allow_response_cache", sa.Boolean(), nullable=False, server_default=sa.true()),
    )

    op.create_table(
        "model_policies",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("provider", sa.String(length=24), nullable=False),
        sa.Column("model", sa.String(length=160), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("max_context_tokens", sa.Integer(), nullable=True),
        sa.Column("max_prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("max_completion_tokens", sa.Integer(), nullable=True),
        sa.Column("supports_streaming", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("supports_tool_calling", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "supports_structured_outputs",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "provider",
            "model",
            name="uq_model_policy_provider_model",
        ),
    )


def downgrade() -> None:
    op.drop_table("model_policies")
    op.drop_column("teams", "allow_response_cache")
    op.drop_column("teams", "allow_structured_outputs")
    op.drop_column("teams", "allow_tool_calling")
    op.drop_column("teams", "allow_streaming")
    op.drop_column("teams", "max_context_tokens")
    op.drop_column("teams", "max_completion_tokens")
    op.drop_column("teams", "max_prompt_tokens")
