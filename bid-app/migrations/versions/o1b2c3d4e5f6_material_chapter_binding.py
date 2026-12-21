"""新增 material_chapter_binding：材料导入→AI 识别→人工确认→填入标书章节。

AI 只生成 pending 建议，人工确认转 confirmed，标书组装只读取 confirmed；
归属维度 project_id + owner_id，禁止跨租户读写。

Revision ID: o1b2c3d4e5f6
Revises: n0a1b2c3d4e5
Create Date: 2026-12-19
"""
from alembic import op
import sqlalchemy as sa

revision = "o1b2c3d4e5f6"
down_revision = "n0a1b2c3d4e5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "material_chapter_binding",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=True),
        sa.Column("material_id", sa.Integer(), nullable=False),
        sa.Column("file_name", sa.String(255), nullable=False, server_default=""),
        sa.Column("file_path", sa.String(512), nullable=False, server_default=""),
        sa.Column("chapter_no", sa.Integer(), nullable=True),
        sa.Column("chapter_title", sa.String(255), nullable=False, server_default=""),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("match_source", sa.String(16), nullable=False, server_default="rule"),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="0"),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("note", sa.String(512), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("project_id", "material_id", name="uq_material_binding_project"),
    )
    for col in ("project_id", "owner_id", "material_id", "status"):
        op.create_index(f"ix_material_chapter_binding_{col}", "material_chapter_binding", [col], unique=False)


def downgrade() -> None:
    for col in ("project_id", "owner_id", "material_id", "status"):
        op.drop_index(f"ix_material_chapter_binding_{col}", table_name="material_chapter_binding")
    op.drop_table("material_chapter_binding")
