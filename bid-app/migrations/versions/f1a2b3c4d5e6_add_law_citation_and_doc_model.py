"""要求项关联法规、标书签发版本模型标识（PRD F4 / §11）。

Revision ID: f1a2b3c4d5e6
Revises: c7d3e5f9a1b2
Create Date: 2026-12-15
"""
from alembic import op
import sqlalchemy as sa

revision = "f1a2b3c4d5e6"
down_revision = "c7d3e5f9a1b2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "requirement_item",
        sa.Column("law_citation", sa.Text(), nullable=False, server_default=""),
    )
    op.add_column(
        "bid_doc_version",
        sa.Column("model_name", sa.String(length=128), nullable=False, server_default=""),
    )
    for table in ("company_cert", "company_performance", "award_record"):
        op.add_column(
            table,
            sa.Column("is_demo", sa.Boolean(), nullable=False, server_default=sa.false()),
        )


def downgrade() -> None:
    for table in ("award_record", "company_performance", "company_cert"):
        op.drop_column(table, "is_demo")
    op.drop_column("bid_doc_version", "model_name")
    op.drop_column("requirement_item", "law_citation")
