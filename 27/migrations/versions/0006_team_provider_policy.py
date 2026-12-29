"""Add team-level provider and model allowlists.

Revision ID: 0006_team_provider_policy
Revises: 0005_response_cache_usage
"""

from alembic import op
import sqlalchemy as sa


revision = "0006_team_provider_policy"
down_revision = "0005_response_cache_usage"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("teams", sa.Column("allowed_providers", sa.JSON(), nullable=True))
    op.add_column("teams", sa.Column("allowed_models", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("teams", "allowed_models")
    op.drop_column("teams", "allowed_providers")
