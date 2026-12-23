"""异步任务 worker：可启动多个进程并行消费数据库队列。

用法：
    python -m app.worker            # 持续轮询
    python -m app.worker --once     # 只处理一条（测试/运维）
    python -m app.worker --poll 0.5 # 自定义轮询间隔（秒）
"""
import argparse
import logging
import os
import signal
import socket
import sys
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from app.tasks import queue
from app.tasks.handlers import HANDLERS

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("bid-worker")

_STOP = False


def _handle_signal(signum, frame):  # noqa: ARG001
    global _STOP
    _STOP = True


def process_one(worker_id: str) -> int | None:
    """领取并执行一条任务，返回任务 ID；队列为空返回 None。"""
    job = queue.claim_next(worker_id)
    if job is None:
        return None
    job_id, task_type, payload = job["id"], job["task_type"], job.get("payload") or {}
    owner_user_id = job.get("owner_user_id")
    if owner_user_id is None:
        # 无归属任务不信任 payload.user_id：直接置为失败，不重试（docs/06 §3.6）
        error = "任务缺少服务端固化的归属（owner_user_id），拒绝执行"
        queue.fail(job_id, error)
        logger.warning("任务 #%s %s", job_id, error)
        return job_id
    # 执行身份以服务端固化的任务归属为准，覆盖 payload 中的 user_id
    payload = {**payload, "user_id": owner_user_id}
    handler = HANDLERS.get(task_type)
    logger.info("领取任务 #%s %s（第 %s 次尝试）", job_id, task_type, job["attempts"])
    try:
        if handler is None:
            raise ValueError(f"未注册的任务类型：{task_type}")
        result = handler(payload)
        queue.complete(job_id, result)
        logger.info("任务 #%s 执行成功", job_id)
    except Exception as exc:  # noqa: BLE001 任务失败进入重试/失败状态
        final_status = queue.fail_or_retry(job_id, str(exc))
        logger.warning("任务 #%s 执行失败（%s）：%s", job_id, final_status, exc)
    return job_id


def ensure_schema() -> None:
    """worker 可能先于 API 启动：与 API 使用同一套 Alembic 迁移逻辑。"""
    from app.main import init_schema
    from app.models import bidding, job, tender, user  # noqa: F401 注册全部模型

    init_schema()


def main() -> None:
    parser = argparse.ArgumentParser(description="智标 BidAI 异步任务 worker")
    parser.add_argument("--once", action="store_true", help="只处理一条任务后退出")
    parser.add_argument("--poll", type=float, default=0.3, help="队列空闲时的轮询间隔秒数")
    parser.add_argument(
        "--concurrency", type=int, default=3, help="单进程内并行执行的任务数（默认 3）"
    )
    args = parser.parse_args()

    ensure_schema()
    worker_id = f"{socket.gethostname()}-{os.getpid()}"
    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    logger.info("worker 启动：%s（并发 %s，轮询 %ss）", worker_id, args.concurrency, args.poll)

    if args.once:
        queue.reclaim_stale()
        handled = process_one(worker_id)
        logger.info("处理任务：%s", handled)
        return

    reclaimed = queue.reclaim_stale()
    if reclaimed:
        logger.info("启动时回收僵尸任务 %s 条", reclaimed)
    last_reclaim = time.time()
    poll = max(0.1, args.poll)

    def _safe_process() -> int | None:
        try:
            return process_one(worker_id)
        except Exception as exc:  # noqa: BLE001 数据库短暂不可用不应导致 worker 退出
            logger.warning("领取任务异常，稍后重试：%s", exc)
            return None

    if args.concurrency <= 1:
        while not _STOP:
            if time.time() - last_reclaim > 60:
                queue.reclaim_stale()
                last_reclaim = time.time()
            if _safe_process() is None:
                time.sleep(poll)
    else:
        # 多车道消费：各 handler 使用独立 SessionLocal，queue.claim_next 靠原子 UPDATE 抢占，
        # 因此同一 worker 内多条长任务（抽取/自查/草稿）可并行执行而不重复领取。
        with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            futures: set = set()
            while not _STOP:
                if time.time() - last_reclaim > 60:
                    queue.reclaim_stale()
                    last_reclaim = time.time()
                while len(futures) < args.concurrency and not _STOP:
                    futures.add(pool.submit(_safe_process))
                if not futures:
                    break
                done, futures = wait(futures, timeout=poll, return_when=FIRST_COMPLETED)
                if not any(f.result() for f in done):
                    time.sleep(poll)
    logger.info("worker 退出：%s", worker_id)


if __name__ == "__main__":
    sys.exit(main())
