"""版本唯一约束与任务归属回填辅助（无 app.* 依赖，供 Alembic 迁移与 schema_sync 共用）。"""
import json

import sqlalchemy as sa

from bid_shared.ids import parse_owner_id


def dedupe_versioned_table(conn, table: str) -> None:
    """消除指定表 (project_id, version) 重复：保留每组最小 id，其余递增重命名，不删数据。

    table 仅允许硬编码常量，不接受外部输入。
    """
    rows = conn.execute(
        sa.text(f"SELECT id, project_id, version FROM {table} ORDER BY project_id, version, id")  # noqa: S608
    ).fetchall()
    occupied = {(int(r.project_id), int(r.version)) for r in rows}
    seen: set[tuple] = set()
    for row in rows:
        key = (int(row.project_id), int(row.version))
        if key in seen:
            candidate = key[1] + 1
            while (key[0], candidate) in occupied or (key[0], candidate) in seen:
                candidate += 1
            seen.add((key[0], candidate))
            conn.execute(
                sa.text(f"UPDATE {table} SET version = :v WHERE id = :id").bindparams(  # noqa: S608
                    v=candidate, id=row.id
                )
            )
        else:
            seen.add(key)


def has_unique_index(inspector, table: str, columns: list[str]) -> bool:
    """表上是否已存在指定列顺序的唯一索引或唯一约束。"""
    for idx in inspector.get_indexes(table):
        if idx.get("unique") and list(idx.get("column_names") or []) == columns:
            return True
    for cons in inspector.get_unique_constraints(table):
        if list(cons.get("column_names") or []) == columns:
            return True
    return False


def backfill_job_owner(conn, table: str = "task_job") -> None:
    """回填历史 task_job.owner_user_id：从 payload_json.user_id 提取，无法解析/不存在用户保持 NULL。"""
    rows = conn.execute(sa.text(f"SELECT id, payload_json FROM {table} WHERE owner_user_id IS NULL")).fetchall()
    if not rows:
        return
    try:
        valid_users = {int(r[0]) for r in conn.execute(sa.text("SELECT id FROM user")).fetchall()}
    except Exception:  # noqa: BLE001 无 user 表时无法确认归属，全部保持 NULL（fail-closed）
        valid_users = set()
    for job_id, payload_json in rows:
        if not payload_json:
            continue
        try:
            payload = json.loads(payload_json)
        except (TypeError, ValueError):
            continue
        owner_id = parse_owner_id(payload.get("user_id") if isinstance(payload, dict) else None)
        if owner_id is None or owner_id not in valid_users:
            continue
        conn.execute(
            sa.text(f"UPDATE {table} SET owner_user_id = :owner WHERE id = :jid").bindparams(
                owner=owner_id, jid=job_id
            )
        )
