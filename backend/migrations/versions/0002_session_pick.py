"""dial_sessions.pick: which leads of the stages a run calls

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-22 15:40:00
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "dial_sessions",
        sa.Column("pick", sa.String(length=20), nullable=False, server_default="all"),
    )


def downgrade() -> None:
    op.drop_column("dial_sessions", "pick")
