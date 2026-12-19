"""company_cert / company_staff_cert 增加 owner_id：标书烘焙跨租户证书泄露修复。

签字标书会把企业证书烘焙进 sections_json 并导出为 docx（流转到招标人），
此前 _assemble_sections 无条件全表拉取证书，会把其他租户的资质烘焙进本项目标书。
加归属列后：写入落本人 id、标书烘焙按项目 owner 过滤；历史行保持 NULL
（无主共享数据，仅管理员可见可用），不臆测归属。

Revision ID: m8g9c0d1e2f3
Revises: k6f7a8b9c0d1
Create Date: 2026-12-18
"""
from alembic import op
import sqlalchemy as sa

revision = "m8g9c0d1e2f3"
down_revision = "k6f7a8b9c0d1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("company_cert", sa.Column("owner_id", sa.Integer(), nullable=True))
    op.create_index("ix_company_cert_owner_id", "company_cert", ["owner_id"], unique=False)
    op.add_column("company_staff_cert", sa.Column("owner_id", sa.Integer(), nullable=True))
    op.create_index("ix_company_staff_cert_owner_id", "company_staff_cert", ["owner_id"], unique=False)
    # 历史行 owner_id=NULL：不臆测归属；查询层对普通用户 fail-closed，仅管理员可见可用。


def downgrade() -> None:
    op.drop_index("ix_company_staff_cert_owner_id", table_name="company_staff_cert")
    op.drop_column("company_staff_cert", "owner_id")
    op.drop_index("ix_company_cert_owner_id", table_name="company_cert")
    op.drop_column("company_cert", "owner_id")
