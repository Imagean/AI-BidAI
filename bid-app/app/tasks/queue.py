"""数据库任务队列：入队、原子领取、完成/重试与查询。

不依赖外部消息中间件：多个 worker 进程共享数据库，通过带条件的 UPDATE 原子领取任务，
同一任务不会被重复执行；失败按指数退避重试，超过 max_attempts 置为 failed。
"""
import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, update

from app.db.session import SessionLocal
from app.models.job import TaskJob

# worker 崩溃后，running 超过该时长视为僵尸任务并回收
STALE_SECONDS = 600


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _serialize(job: TaskJob, include_payload: bool = False) -> dict:
    data = {
        "id": job.id,
        "task_type": job.task_type,
        "owner_user_id": job.owner_user_id,
        "status": job.status,
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "worker_id": job.worker_id,
        "error": job.error,
        "result": json.loads(job.result_json) if job.result_json else None,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
    }
    if include_payload:
        data["payload"] = json.loads(job.payload_json or "{}")
    return data


def enqueue(task_type: str, payload: dict, max_attempts: int = 3, owner_user_id: int | None = None) -> dict:
    """入队。owner_user_id 由服务端调用方显式传入并固化，作为后续授权的可信归属。"""
    with SessionLocal() as db:
        job = TaskJob(
            task_type=task_type,
            owner_user_id=owner_user_id,
            payload_json=json.dumps(payload, ensure_ascii=False),
            status="pending",
            attempts=0,
            max_attempts=max(1, min(10, int(max_attempts))),
            next_run_at=_now(),
        )
        db.add(job)
        db.commit()
        db.refresh(job)
        return _serialize(job, include_payload=True)


def claim_next(worker_id: str) -> dict | None:
    """原子领取一条待执行任务；并发 worker 只有一个能成功。"""
    with SessionLocal() as db:
        job = (
            db.query(TaskJob)
            .filter(TaskJob.status == "pending", TaskJob.next_run_at <= _now())
            .order_by(TaskJob.id)
            .first()
        )
        if job is None:
            return None
        result = db.execute(
            update(TaskJob)
            .where(TaskJob.id == job.id, TaskJob.status == "pending")
            .values(status="running", worker_id=worker_id, attempts=TaskJob.attempts + 1, started_at=_now())
        )
        db.commit()
        if result.rowcount != 1:
            return None
        db.refresh(job)
        return _serialize(job, include_payload=True)


def reclaim_stale(timeout_seconds: int = STALE_SECONDS) -> int:
    """回收 worker 崩溃后长期停留在 running 的任务：未超上限回到 pending，否则 failed。"""
    cutoff = _now() - timedelta(seconds=max(0, timeout_seconds))
    reclaimed = 0
    with SessionLocal() as db:
        rows = db.query(TaskJob).filter(TaskJob.status == "running", TaskJob.started_at < cutoff).all()
        for job in rows:
            if job.attempts >= job.max_attempts:
                job.status = "failed"
                job.error = "worker 超时未完成，任务已失败"
                job.finished_at = _now()
            else:
                job.status = "pending"
                job.worker_id = ""
                job.next_run_at = _now()
                job.error = "worker 超时，任务重新入队"
            reclaimed += 1
        db.commit()
    return reclaimed


def retry(job_id: int) -> bool:
    """人工重试失败/取消的任务。"""
    with SessionLocal() as db:
        result = db.execute(
            update(TaskJob)
            .where(TaskJob.id == job_id, TaskJob.status.in_(["failed", "cancelled"]))
            .values(
                status="pending",
                attempts=0,
                worker_id="",
                error="",
                result_json="",
                next_run_at=_now(),
                started_at=None,
                finished_at=None,
            )
        )
        db.commit()
        return result.rowcount == 1


def stats() -> dict:
    """队列概览：各状态数量、活跃 worker、近期任务平均耗时。"""
    with SessionLocal() as db:
        counts = dict(
            db.query(TaskJob.status, func.count(TaskJob.id)).group_by(TaskJob.status).all()
        )
        running_workers = sorted(
            {
                row[0]
                for row in db.query(TaskJob.worker_id).filter(TaskJob.status == "running", TaskJob.worker_id != "").all()
            }
        )
        finished = (
            db.query(TaskJob)
            .filter(TaskJob.status == "success", TaskJob.started_at.isnot(None), TaskJob.finished_at.isnot(None))
            .order_by(TaskJob.id.desc())
            .limit(200)
            .all()
        )
    durations = [
        (j.finished_at - j.started_at).total_seconds() * 1000
        for j in finished
        if j.finished_at and j.started_at
    ]
    return {
        "total": sum(counts.values()),
        "pending": counts.get("pending", 0),
        "running": counts.get("running", 0),
        "success": counts.get("success", 0),
        "failed": counts.get("failed", 0),
        "cancelled": counts.get("cancelled", 0),
        "workers": running_workers,
        "avg_duration_ms": round(sum(durations) / len(durations), 1) if durations else 0,
    }


def complete(job_id: int, result: dict) -> None:
    with SessionLocal() as db:
        db.execute(
            update(TaskJob)
            .where(TaskJob.id == job_id)
            .values(
                status="success",
                result_json=json.dumps(result or {}, ensure_ascii=False, default=str),
                finished_at=_now(),
                error="",
            )
        )
        db.commit()


def fail(job_id: int, error: str) -> None:
    """直接把任务置为 failed（不再重试），用于无归属等不可恢复场景。"""
    with SessionLocal() as db:
        db.execute(
            update(TaskJob)
            .where(TaskJob.id == job_id)
            .values(status="failed", error=error[:500], finished_at=_now())
        )
        db.commit()


def fail_or_retry(job_id: int, error: str) -> str:
    """失败重试：未超过上限回到 pending，否则 failed。返回最终状态。"""
    with SessionLocal() as db:
        job = db.get(TaskJob, job_id)
        if job is None:
            return "missing"
        if job.attempts >= job.max_attempts:
            job.status = "failed"
            job.error = error[:500]
            job.finished_at = _now()
        else:
            job.status = "pending"
            job.error = error[:500]
            job.next_run_at = _now() + timedelta(seconds=5 * job.attempts)
            job.worker_id = ""
        db.commit()
        return job.status


def get_job(job_id: int) -> dict | None:
    with SessionLocal() as db:
        job = db.get(TaskJob, job_id)
        return _serialize(job, include_payload=True) if job else None


def list_jobs(status: str = "", task_type: str = "", limit: int = 50) -> list[dict]:
    with SessionLocal() as db:
        query = db.query(TaskJob)
        if status:
            query = query.filter(TaskJob.status == status)
        if task_type:
            query = query.filter(TaskJob.task_type == task_type)
        rows = query.order_by(TaskJob.id.desc()).limit(max(1, min(200, limit))).all()
        return [_serialize(row) for row in rows]


def cancel(job_id: int) -> bool:
    with SessionLocal() as db:
        result = db.execute(
            update(TaskJob)
            .where(TaskJob.id == job_id, TaskJob.status == "pending")
            .values(status="cancelled", finished_at=_now())
        )
        db.commit()
        return result.rowcount == 1
