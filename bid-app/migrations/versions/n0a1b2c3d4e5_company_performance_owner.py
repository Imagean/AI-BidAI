"""company_performance 增加 owner_id：企业业绩库跨租户读写删修复。

业绩库此前没有任何归属维度：任意认证用户可读取、新增、删除全部租户的业绩
（含 file_path / remark），删除还会连带清理 RAG 向量。加归属列后：写入落本人 id、
列表按归属过滤、删除做归属校验；历史行保持 NULL（无主共享数据，仅管理员可见可用），
不臆测归属。

Revision ID: n0a1b2c3d4e5
Revises: m8g9c0d1e2f3
Create Date: 2026-12-18
"""
from alembic import op
import sqlalchemy as sa

revision = "n0a1b2c3d4e5"
down_revision = "m8g9c0d1e2f3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("company_performance", sa.Column("owner_id", sa.Integer(), nullable=True))
    op.create_index("ix_company_performance_owner_id", "company_performance", ["owner_id"], unique=False)
    # 历史行 owner_id=NULL：不臆测归属；查询层对普通用户 fail-closed，仅管理员可见可用。


def downgrade() -> None:
    op.drop_index("ix_company_performance_owner_id", table_name="company_performance")
    op.drop_column("company_performance", "owner_id")
