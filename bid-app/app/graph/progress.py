"""符合性自查流水线进度（数据库存储，支持多 worker / 多进程）。

进度写入共享数据库的 check_progress 表，前端轮询 /check/progress 读取；
逐条判定使用原子 UPDATE 累加，避免并行分支丢更新。
"""
from datetime import datetime, timezone
from functools import wraps
import threading

from sqlalchemy import update

from app.db.session import SessionLocal
from app.models.job import CheckProgress

# 并行 judge 分支会同时写进度；单连接（测试 StaticPool）或 SQLite 写锁下需串行化
_LOCK = threading.Lock()


def _serialized(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        with _LOCK:
            return fn(*args, **kwargs)

    return wrapper


STAGE_ORDER = ["prepare", "llm", "judge", "confirm", "verify", "persist", "done"]
VERDICT_FIELDS = {
    "pass": "pass_count",
    "partial": "partial_count",
    "fail": "fail_count",
    "insufficient": "insufficient_count",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _row(db, project_id: int) -> CheckProgress | None:
    return db.query(CheckProgress).filter(CheckProgress.project_id == project_id).first()


@_serialized
def start(project_id: int, total: int) -> None:
    with SessionLocal() as db:
        row = _row(db, project_id)
        if row is None:
            row = CheckProgress(project_id=project_id)
            db.add(row)
        row.status = "running"
        row.stage = "prepare"
        row.total = total
        row.done = 0
        row.pass_count = 0
        row.partial_count = 0
        row.fail_count = 0
        row.insufficient_count = 0
        row.percent = 0
        row.error = ""
        row.started_at = _now()
        row.updated_at = _now()
        db.commit()


@_serialized
def set_stage(project_id: int, stage: str, status: str = "running") -> None:
    with SessionLocal() as db:
        if _row(db, project_id) is None:
            db.add(CheckProgress(project_id=project_id, total=0, stage=stage, status=status, updated_at=_now()))
        else:
            db.execute(
                update(CheckProgress)
                .where(CheckProgress.project_id == project_id)
                .values(stage=stage, status=status, updated_at=_now())
            )
        db.commit()


@_serialized
def item_done(project_id: int, verdict: str) -> None:
    values = {"done": CheckProgress.done + 1, "updated_at": _now(), "stage": "judge"}
    field = VERDICT_FIELDS.get(verdict)
    if field:
        values[field] = getattr(CheckProgress, field) + 1
    with SessionLocal() as db:
        db.execute(update(CheckProgress).where(CheckProgress.project_id == project_id).values(**values))
        db.commit()


@_serialized
def finish(project_id: int, summary: dict) -> None:
    total = summary.get("total", 0)
    with SessionLocal() as db:
        db.execute(
            update(CheckProgress)
            .where(CheckProgress.project_id == project_id)
            .values(
                status="done",
                stage="done",
                total=total,
                done=total,
                pass_count=summary.get("pass", 0),
                partial_count=summary.get("partial", 0),
                fail_count=summary.get("fail", 0),
                insufficient_count=summary.get("insufficient", 0),
                percent=100.0 if total else 0.0,
                updated_at=_now(),
            )
        )
        db.commit()


@_serialized
def fail(project_id: int, error: str) -> None:
    with SessionLocal() as db:
        db.execute(
            update(CheckProgress)
            .where(CheckProgress.project_id == project_id)
            .values(status="failed", error=error[:200], updated_at=_now())
        )
        db.commit()


def snapshot(project_id: int) -> dict:
    with SessionLocal() as db:
        row = _row(db, project_id)
        if row is None:
            return {
                "status": "idle",
                "stage": "",
                "total": 0,
                "done": 0,
                "pass": 0,
                "partial": 0,
                "fail": 0,
                "insufficient": 0,
                "percent": 0,
            }
        return {
            "status": row.status,
            "stage": row.stage,
            "total": row.total,
            "done": row.done,
            "pass": row.pass_count,
            "partial": row.partial_count,
            "fail": row.fail_count,
            "insufficient": row.insufficient_count,
            "percent": row.percent,
            "error": row.error,
            "started_at": row.started_at.isoformat() if row.started_at else None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }
