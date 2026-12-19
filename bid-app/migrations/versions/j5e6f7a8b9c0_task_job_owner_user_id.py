"""task_job 增加 owner_user_id：任务归属一等公民，供 get_task 授权可信判断。

Revision ID: j5e6f7a8b9c0
Revises: i4d5e6f7a8b9
Create Date: 2026-12-17
"""
from alembic import op
import sqlalchemy as sa

from bid_shared.versioning import backfill_job_owner

revision = "j5e6f7a8b9c0"
down_revision = "i4d5e6f7a8b9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "task_job",
        sa.Column("owner_user_id", sa.Integer(), nullable=True),
    )
    op.create_index("ix_task_job_owner_user_id", "task_job", ["owner_user_id"], unique=False)
    # 回填历史行：仅固化能对应真实用户的 payload.user_id，无法确认归属的保持 NULL（最小权限）
    backfill_job_owner(op.get_bind())


def downgrade() -> None:
    op.drop_index("ix_task_job_owner_user_id", table_name="task_job")
    op.drop_column("task_job", "owner_user_id")
