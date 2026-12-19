"""为既有库补齐版本唯一约束（去重 + 幂等建索引）。

历史库可能通过 create_all/stamp 到达 head，从未执行过 g2 的唯一索引创建；
本迁移在新 head 上幂等执行：先消除 (project_id, version) 重复，再确保唯一索引存在。

Revision ID: i4d5e6f7a8b9
Revises: h3c4d5e6f7a8
Create Date: 2026-12-17
"""
from alembic import op
import sqlalchemy as sa

from bid_shared.versioning import dedupe_versioned_table, has_unique_index

revision = "i4d5e6f7a8b9"
down_revision = "h3c4d5e6f7a8"
branch_labels = None
depends_on = None

_VERSIONED_TABLES = (
    ("check_report", "uq_check_report_project_version"),
    ("bid_doc_version", "uq_bid_doc_version_project_version"),
)


def upgrade() -> None:
    conn = op.get_bind()
    for table, index_name in _VERSIONED_TABLES:
        dedupe_versioned_table(conn, table)
        inspector = sa.inspect(conn)
        if not has_unique_index(inspector, table, ["project_id", "version"]):
            op.create_index(index_name, table, ["project_id", "version"], unique=True)


def downgrade() -> None:
    # 仅补齐既有约束，不删除已有唯一索引，避免破坏版本号并发安全
    pass
