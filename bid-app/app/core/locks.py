"""进程内并发锁：保护非原子版本号计算（草稿/签发版本）。"""
import threading
from contextlib import contextmanager

_SIGN_LOCK = threading.Lock()
_DRAFT_LOCKS: dict[int, threading.Lock] = {}
_DRAFT_LOCKS_GUARD = threading.Lock()


@contextmanager
def sign_lock():
    with _SIGN_LOCK:
        yield


@contextmanager
def draft_version_lock(project_id: int):
    with _DRAFT_LOCKS_GUARD:
        lock = _DRAFT_LOCKS.setdefault(int(project_id), threading.Lock())
    with lock:
        yield
