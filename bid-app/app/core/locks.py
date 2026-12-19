"""并发控制：进程内短路锁 + 基于 DB 唯一约束的版本分配重试。

重要：进程内 threading.Lock 只在单进程内互斥，无法跨 worker/容器。
版本号分配的正确性依赖数据库层的 (project_id, version) 唯一约束；
本模块提供 commit_versioned()，在唯一约束冲突时 rollback 并重算版本重试，
从而在多进程部署下也不会因重复版本抛未捕获 IntegrityError -> 500。
"""
import threading
from contextlib import contextmanager

from sqlalchemy.exc import IntegrityError

_SIGN_LOCK = threading.Lock()
_DRAFT_LOCKS: dict[int, threading.Lock] = {}
_DRAFT_LOCKS_GUARD = threading.Lock()


@contextmanager
def sign_lock():
    """进程内短路锁：仅减少单进程内的冲突，不作为跨进程屏障。"""
    with _SIGN_LOCK:
        yield


@contextmanager
def draft_version_lock(project_id: int):
    """按项目的进程内短路锁：仅单进程内互斥。"""
    with _DRAFT_LOCKS_GUARD:
        lock = _DRAFT_LOCKS.setdefault(int(project_id), threading.Lock())
    with lock:
        yield


def commit_versioned(db, model, project_id: int, factory, max_retries: int = 8):
    """跨进程安全的「取 MAX(version)+1 -> 插入」提交。

    :param model: 带 project_id / version 列且声明了 (project_id, version) 唯一约束的 ORM 模型
    :param factory: callable(version) -> ORM 实例（由调用方填充除 version 外所有字段）
    :return: (row, version)
    :raises: 重试耗尽后抛最后一次 IntegrityError
    """
    last_exc: IntegrityError | None = None
    for _ in range(max_retries):
        version = 1
        try:
            latest = (
                db.query(model)
                .filter(model.project_id == project_id)
                .order_by(model.version.desc())
                .first()
            )
            version = (int(latest.version) + 1) if latest and latest.version else 1
            row = factory(version)
            db.add(row)
            db.commit()
            return row, version
        except IntegrityError as exc:
            db.rollback()
            # 仅当目标版本已被其它进程占用（唯一约束冲突）时才重试；其它约束错误直接抛出
            conflict = (
                db.query(model)
                .filter(model.project_id == project_id, model.version == version)
                .first()
            )
            if conflict is None:
                raise
            last_exc = exc
            continue
    raise last_exc  # type: ignore[misc]
