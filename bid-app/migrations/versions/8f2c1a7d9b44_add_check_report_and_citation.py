"""add check_report and citation_ok

Revision ID: 8f2c1a7d9b44
Revises: 463ff182aeb6
Create Date: 2026-12-14 12:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "8f2c1a7d9b44"
down_revision: Union[str, Sequence[str], None] = "463ff182aeb6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "check_result",
        sa.Column("citation_ok", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "check_report",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("signed_by", sa.String(length=64), nullable=False),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("summary_json", sa.Text(), nullable=False),
        sa.Column("results_json", sa.Text(), nullable=False),
        sa.Column("note", sa.String(length=255), nullable=False),
        sa.Column("signed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["tender_project.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_check_report_project_id", "check_report", ["project_id"])


def downgrade() -> None:
    op.drop_index("ix_check_report_project_id", table_name="check_report")
    op.drop_table("check_report")
    op.drop_column("check_result", "citation_ok")
