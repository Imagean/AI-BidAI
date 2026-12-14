"""project_task 增加 manual_override：自动任务同步时尊重人工修改

Revision ID: c7d3e5f9a1b2
Revises: 8f2c1a7d9b44
Create Date: 2026-12-14
"""
from alembic import op
import sqlalchemy as sa

revision = "c7d3e5f9a1b2"
down_revision = "8f2c1a7d9b44"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "project_task",
        sa.Column("manual_override", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("project_task", "manual_override")
