"""旧版 create_all 数据库的结构补齐。

历史库已用 create_all 建表但没有 alembic_version 时，直接 `stamp head` 会跳过后续迁移新增的
列/唯一约束（如 h3 双侧定位列、i4 版本唯一索引、j5 任务归属列）。这里按当前 ORM 元数据幂等
补齐缺表、缺列与唯一约束，并回填 j5 的任务归属，再交由调用方写入基线版本。
"""
import importlib
import logging
import re

import sqlalchemy as sa

from bid_shared.versioning import (
    backfill_job_owner,
    dedupe_versioned_table,
    has_unique_index,
)

logger = logging.getLogger(__name__)

_VERSION_COLUMNS = ["project_id", "version"]


def _default_sql(column) -> str | None:
    """为新增的非空列推导 SQL DEFAULT 字面量；可空列返回 None（保持 NULL）。"""
    if column.server_default is not None:
        arg = getattr(column.server_default, "arg", None)
        text_val = getattr(arg, "text", arg)
        if isinstance(text_val, str):
            if text_val.startswith("'") or re.fullmatch(r"-?\d+(\.\d+)?", text_val):
                return text_val
            if text_val.upper() in ("TRUE", "FALSE", "CURRENT_TIMESTAMP"):
                return text_val
            return "'" + text_val.replace("'", "''") + "'"
        return str(text_val) if text_val is not None else None
    if isinstance(column.type, (sa.String, sa.UnicodeText)):
        return "''"
    if isinstance(column.type, sa.Boolean):
        return "0"
    if isinstance(column.type, (sa.Integer, sa.BigInteger, sa.SmallInteger, sa.Float, sa.Numeric)):
        return "0"
    # 时间/日期/二进制等无安全字面量默认值的类型：返回 None，由调用方按可空列补齐并告警，
    # 不臆造 1970 等占位时间（docs/05 §1 统一时间口径）。
    return None


def _ddl_for_new_column(dialect, table: str, column) -> list[str]:
    """生成新增列的 DDL 语句列表（按方言处理 MySQL TEXT/BLOB 不允许字面量 DEFAULT 的限制）。"""
    preparer = dialect.identifier_preparer
    t_name = preparer.quote(table)
    c_name = preparer.quote(column.name)
    type_sql = column.type.compile(dialect)
    base = f"ALTER TABLE {t_name} ADD COLUMN {c_name} {type_sql}"
    if column.nullable:
        if column.server_default is not None:
            default_sql = _default_sql(column)
            if default_sql is not None:
                return [f"{base} DEFAULT {default_sql}"]
        return [base]
    is_large_text = isinstance(column.type, (sa.Text, sa.LargeBinary))
    if (dialect.name or "").startswith("mysql") and is_large_text:
        # MySQL 8 的 TEXT/BLOB 不能带字面量 DEFAULT：先可空加列 → 回填 → 收紧 NOT NULL
        return [
            base,
            f"UPDATE {t_name} SET {c_name} = '' WHERE {c_name} IS NULL",
            f"ALTER TABLE {t_name} MODIFY COLUMN {c_name} {type_sql} NOT NULL",
        ]
    default_sql = _default_sql(column)
    if default_sql is None:
        logger.warning("旧库补列 %s.%s：非空但无可用默认值，按可空补齐", table, column.name)
        return [base]
    return [f"{base} DEFAULT {default_sql} NOT NULL"]


def ensure_legacy_schema(engine) -> None:
    """幂等补齐旧库缺表/缺列/缺失唯一约束（(project_id, version) 先去重再建唯一索引）。"""
    from app.db.session import Base

    for module in ("app.models.bidding", "app.models.job", "app.models.tender", "app.models.user"):
        importlib.import_module(module)
    Base.metadata.create_all(bind=engine)
    dialect = engine.dialect
    preparer = dialect.identifier_preparer
    for table in Base.metadata.sorted_tables:
        inspector = sa.inspect(engine)
        existing_cols = {c["name"] for c in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name in existing_cols:
                continue
            steps = _ddl_for_new_column(dialect, table.name, column)
            with engine.begin() as conn:
                for stmt in steps:
                    conn.execute(sa.text(stmt))
            logger.info("旧库补齐列 %s.%s", table.name, column.name)

        inspector = sa.inspect(engine)
        existing_indexes = {i["name"] for i in inspector.get_indexes(table.name)}
        for index in table.indexes:
            name = index.name or f"ix_{table.name}_{'_'.join(c.name for c in index.columns)}"
            if name in existing_indexes:
                continue
            index.create(bind=engine, checkfirst=True)
        inspector = sa.inspect(engine)
        for constraint in table.constraints:
            if not isinstance(constraint, sa.UniqueConstraint):
                continue
            cols = [c.name for c in constraint.columns]
            if has_unique_index(inspector, table.name, cols):
                continue
            # 建唯一索引前仅对版本化表 (project_id, version) 去重：这类重复是历史版本迭代的正常残留，
            # 递增 version 不破坏业务语义。其他业务唯一列（user.username/system_config.key 等）绝不改写，
            # 若历史库真有重复，交由下方 CREATE UNIQUE INDEX 失败的降级路径告警跳过。
            with engine.begin() as conn:
                if cols == _VERSION_COLUMNS:
                    dedupe_versioned_table(conn, table.name)
            name = constraint.name or f"uq_{table.name}_{'_'.join(cols)}"
            cols_sql = ", ".join(preparer.quote(c) for c in cols)
            try:
                with engine.begin() as conn:
                    conn.execute(
                        sa.text(
                            f"CREATE UNIQUE INDEX {preparer.quote(name)} ON {preparer.quote(table.name)} ({cols_sql})"
                        )
                    )
                logger.info("旧库补齐唯一约束 %s(%s)", table.name, ", ".join(cols))
            except Exception as exc:  # noqa: BLE001 去重仍失败（如数值列重复）时记录但不阻断启动
                logger.warning("旧库补齐唯一约束 %s(%s) 失败，跳过以免阻断启动：%s", table.name, ", ".join(cols), exc)
            inspector = sa.inspect(engine)
    with engine.begin() as conn:
        backfill_job_owner(conn)
