"""answer_asset 增加 owner_id：应答资产归属隔离，堵住跨租户泄露与 IDOR。

Revision ID: k6f7a8b9c0d1
Revises: j5e6f7a8b9c0
Create Date: 2026-12-18
"""
from alembic import op
import sqlalchemy as sa

revision = "k6f7a8b9c0d1"
down_revision = "j5e6f7a8b9c0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("answer_asset", sa.Column("owner_id", sa.Integer(), nullable=True))
    op.create_index("ix_answer_asset_owner_id", "answer_asset", ["owner_id"], unique=False)
    # 历史行保持 owner_id=NULL（无主）：不臆测归属，查询层对普通用户 fail-closed，
    # 仅管理员可见/可管理，避免把商业敏感资产错误暴露给任意租户。


def downgrade() -> None:
    op.drop_index("ix_answer_asset_owner_id", table_name="answer_asset")
    op.drop_column("answer_asset", "owner_id")
