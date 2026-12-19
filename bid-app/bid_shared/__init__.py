"""应用与 Alembic 迁移共用的无依赖基础工具（不导入 app.*，避免分层倒置与逻辑重复）。"""
from bid_shared.ids import parse_owner_id
from bid_shared.versioning import (
    backfill_job_owner,
    dedupe_versioned_table,
    has_unique_index,
)

__all__ = [
    "parse_owner_id",
    "backfill_job_owner",
    "dedupe_versioned_table",
    "has_unique_index",
]
