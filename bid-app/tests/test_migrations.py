"""Alembic 首版迁移测试：在临时 SQLite 上 upgrade head，核对关键表。"""
import os
import tempfile
from pathlib import Path

import pytest

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

BASE_DIR = Path(__file__).resolve().parent.parent


def test_initial_migration_upgrade_head():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    url = f"sqlite:///{path}"
    cfg = Config(str(BASE_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BASE_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    try:
        command.upgrade(cfg, "head")
        engine = create_engine(url)
        tables = set(inspect(engine).get_table_names())
        engine.dispose()
        assert "alembic_version" in tables
        assert {
            "user",
            "role",
            "tender_project",
            "requirement_item",
            "check_result",
            "task_job",
            "check_progress",
            "bid_doc_version",
            "precheck_price",
            "answer_asset_meta",
        } <= tables
        assert len(tables) >= 39
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def test_legacy_schema_repair_adds_columns_and_unique_indexes():
    """旧 create_all 库（无 alembic_version）stamp head 前补齐缺列、去重并建唯一索引。"""
    from sqlalchemy import text

    from app.db.schema_sync import ensure_legacy_schema

    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    url = f"sqlite:///{path}"
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text("CREATE TABLE check_result (id INTEGER PRIMARY KEY, project_id INTEGER, verdict VARCHAR(16))")
            )
            conn.execute(
                text(
                    "CREATE TABLE check_report (id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, "
                    "version INTEGER NOT NULL, signed_by VARCHAR(64) NOT NULL DEFAULT '', "
                    "model_name VARCHAR(128) NOT NULL DEFAULT '', summary_json TEXT NOT NULL DEFAULT '', "
                    "results_json TEXT NOT NULL DEFAULT '', note VARCHAR(255) NOT NULL DEFAULT '', signed_at DATETIME)"
                )
            )
            conn.execute(text("INSERT INTO check_report (project_id, version) VALUES (1, 1), (1, 1)"))
            conn.execute(
                text(
                    "CREATE TABLE task_job (id INTEGER PRIMARY KEY, task_type VARCHAR(64) NOT NULL DEFAULT '', "
                    "payload_json TEXT NOT NULL DEFAULT '', result_json TEXT NOT NULL DEFAULT '', "
                    "status VARCHAR(16) NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0, "
                    "max_attempts INTEGER NOT NULL DEFAULT 3, error TEXT NOT NULL DEFAULT '', "
                    "worker_id VARCHAR(128) NOT NULL DEFAULT '', next_run_at DATETIME, "
                    "created_at DATETIME, updated_at DATETIME)"
                )
            )
            conn.execute(text("CREATE TABLE user (id INTEGER PRIMARY KEY, username VARCHAR(64))"))
            conn.execute(text("INSERT INTO user (id, username) VALUES (7, 'owner7')"))
            conn.execute(
                text(
                    "INSERT INTO task_job (task_type, payload_json) VALUES ('check_run', '{\"user_id\": 7}')"
                )
            )
            # 伪造/不存在的 user_id 不得被固化为可信归属
            conn.execute(
                text(
                    "INSERT INTO task_job (task_type, payload_json) VALUES ('check_run', '{\"user_id\": 9999}')"
                )
            )
        ensure_legacy_schema(engine)
        inspector = inspect(engine)
        check_cols = {c["name"] for c in inspector.get_columns("check_result")}
        assert {"tender_page", "company_material"} <= check_cols
        company_col = next(c for c in inspector.get_columns("check_result") if c["name"] == "company_material")
        assert company_col["nullable"] is False
        job_cols = {c["name"] for c in inspector.get_columns("task_job")}
        assert "owner_user_id" in job_cols
        with engine.connect() as conn:
            owners = {
                r[0]: r[1]
                for r in conn.execute(text("SELECT payload_json, owner_user_id FROM task_job")).fetchall()
            }
        # j5 回填：仅当 payload.user_id 对应真实用户才固化；不存在的用户保持 NULL（防伪造升级）
        assert owners['{"user_id": 7}'] == 7
        assert owners['{"user_id": 9999}'] is None
        with engine.connect() as conn:
            versions = [r[0] for r in conn.execute(text("SELECT version FROM check_report ORDER BY id")).fetchall()]
        assert len(versions) == 2 and len(set(versions)) == 2
        assert any(idx.get("unique") for idx in inspector.get_indexes("check_report"))
    finally:
        engine.dispose()
        try:
            os.unlink(path)
        except OSError:
            pass


def test_mysql_text_column_ddl_avoids_literal_default():
    """MySQL 下 TEXT/BLOB 非空列不能带字面量 DEFAULT：先生成可空加列、回填、再收紧 NOT NULL。"""
    import sqlalchemy as sa
    from sqlalchemy.dialects import mysql

    from app.db.schema_sync import _ddl_for_new_column

    col = sa.Column("law_citation", sa.Text(), nullable=False)
    steps = _ddl_for_new_column(mysql.dialect(), "check_result", col)
    assert len(steps) == 3
    assert "ADD COLUMN" in steps[0] and "DEFAULT" not in steps[0]
    assert "UPDATE" in steps[1]
    assert "MODIFY COLUMN" in steps[2] and "NOT NULL" in steps[2]
    # 可空列不带 DEFAULT，普通 VARCHAR 非空列仍可直接 DEFAULT '' + NOT NULL
    nullable_col = sa.Column("tender_page", sa.Integer(), nullable=True)
    preparer = mysql.dialect().identifier_preparer
    expected = (
        f"ALTER TABLE {preparer.quote('check_result')} ADD COLUMN {preparer.quote('tender_page')} INTEGER"
    )
    assert _ddl_for_new_column(mysql.dialect(), "check_result", nullable_col) == [expected]
    varchar_col = sa.Column("note", sa.String(255), nullable=False)
    assert "DEFAULT '' NOT NULL" in _ddl_for_new_column(mysql.dialect(), "check_result", varchar_col)[0]
    # 可空列保留显式 server_default；无默认值的时间列不臆造 1970 占位值（降级为可空加列）
    defaulted_col = sa.Column("status", sa.String(16), nullable=True, server_default="pending")
    assert "DEFAULT 'pending'" in _ddl_for_new_column(mysql.dialect(), "task_job", defaulted_col)[0]
    dt_col = sa.Column("finished_at", sa.DateTime(), nullable=False)
    dt_steps = _ddl_for_new_column(mysql.dialect(), "task_job", dt_col)
    assert len(dt_steps) == 1 and "DEFAULT" not in dt_steps[0] and "NOT NULL" not in dt_steps[0]


@pytest.mark.skipif(not os.environ.get("TEST_MYSQL_URL"), reason="未设置 TEST_MYSQL_URL，跳过真实 MySQL 迁移验证")
def test_legacy_schema_repair_on_mysql():
    """可选集成测试：连接真实 MySQL 验证 ensure_legacy_schema 的补列/回填/唯一索引。"""
    from sqlalchemy import text

    from app.db.schema_sync import ensure_legacy_schema

    engine = create_engine(os.environ["TEST_MYSQL_URL"])
    suffix = os.environ.get("TEST_MYSQL_SUFFIX", "legacy_check")
    try:
        with engine.begin() as conn:
            conn.execute(text(f"DROP TABLE IF EXISTS {suffix}_check_report"))
            conn.execute(
                text(
                    f"CREATE TABLE {suffix}_check_report (id INT PRIMARY KEY AUTO_INCREMENT, "
                    "project_id INT NOT NULL, version INT NOT NULL, signed_by VARCHAR(64) NOT NULL DEFAULT '', "
                    "model_name VARCHAR(128) NOT NULL DEFAULT '', summary_json TEXT NOT NULL, "
                    "results_json TEXT NOT NULL, note VARCHAR(255) NOT NULL DEFAULT '', signed_at DATETIME NULL)"
                )
            )
            conn.execute(text(f"INSERT INTO {suffix}_check_report (project_id, version) VALUES (1, 1), (1, 1)"))
        ensure_legacy_schema(engine)
        inspector = inspect(engine)
        assert any(idx.get("unique") for idx in inspector.get_indexes(f"{suffix}_check_report"))
        with engine.connect() as conn:
            count = conn.execute(text(f"SELECT COUNT(*) FROM {suffix}_check_report")).scalar()
        assert count == 2
    finally:
        with engine.begin() as conn:
            conn.execute(text(f"DROP TABLE IF EXISTS {suffix}_check_report"))
        engine.dispose()
