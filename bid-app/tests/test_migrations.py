"""Alembic 首版迁移测试：在临时 SQLite 上 upgrade head，核对关键表。"""
import os
import tempfile
from pathlib import Path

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
