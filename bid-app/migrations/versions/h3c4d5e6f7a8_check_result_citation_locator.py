"""检查结果双侧引用定位字段（招标页码 + 企业材料）。

Revision ID: h3c4d5e6f7a8
Revises: g2b3c4d5e6f7
Create Date: 2026-12-15
"""
from alembic import op
import sqlalchemy as sa

revision = "h3c4d5e6f7a8"
down_revision = "g2b3c4d5e6f7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("check_result", sa.Column("tender_page", sa.Integer(), nullable=True))
    op.add_column(
        "check_result",
        sa.Column("company_material", sa.String(length=255), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("check_result", "company_material")
    op.drop_column("check_result", "tender_page")
