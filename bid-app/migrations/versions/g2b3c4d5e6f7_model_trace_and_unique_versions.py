"""检查/草稿实际模型标识 + 签发版本唯一约束。

Revision ID: g2b3c4d5e6f7
Revises: f1a2b3c4d5e6
Create Date: 2026-12-15
"""
from alembic import op
import sqlalchemy as sa

from bid_shared.versioning import dedupe_versioned_table

revision = "g2b3c4d5e6f7"
down_revision = "f1a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("check_result", sa.Column("model_name", sa.String(length=128), nullable=False, server_default=""))
    op.add_column("bid_draft", sa.Column("model_name", sa.String(length=128), nullable=False, server_default=""))
    # 旧版本非原子分配可能产生重复版本号，先去重再建唯一索引，避免迁移失败/静默回退
    conn = op.get_bind()
    dedupe_versioned_table(conn, "check_report")
    dedupe_versioned_table(conn, "bid_doc_version")
    op.create_index("uq_check_report_project_version", "check_report", ["project_id", "version"], unique=True)
    op.create_index("uq_bid_doc_version_project_version", "bid_doc_version", ["project_id", "version"], unique=True)


def downgrade() -> None:
    op.drop_index("uq_bid_doc_version_project_version", table_name="bid_doc_version")
    op.drop_index("uq_check_report_project_version", table_name="check_report")
    op.drop_column("bid_draft", "model_name")
    op.drop_column("check_result", "model_name")
