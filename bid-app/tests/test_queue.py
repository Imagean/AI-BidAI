"""工程质量项测试：数据库进度存储与多 worker 任务队列。"""
import pytest


@pytest.fixture(scope="module")
def auth_headers(client):
    from tests.conftest import admin_login

    return admin_login(client)


def test_progress_persisted_in_db(client, auth_headers):
    """进度写入数据库，可被另一请求/worker 读取。"""
    pid = client.post("/api/projects", headers=auth_headers, json={"name": "进度持久化测试项目"}).json()["data"]["id"]
    idle = client.get(f"/api/projects/{pid}/check/progress", headers=auth_headers).json()["data"]
    assert idle["status"] == "idle"

    from app.services import check_progress as progress

    progress.start(pid, 3)
    progress.item_done(pid, "pass")
    progress.item_done(pid, "fail")
    snap = client.get(f"/api/projects/{pid}/check/progress", headers=auth_headers).json()["data"]
    assert snap["status"] == "running"
    assert snap["total"] == 3
    assert snap["done"] == 2
    assert snap["pass"] == 1
    assert snap["fail"] == 1

    progress.finish(pid, {"total": 3, "pass": 2, "partial": 0, "fail": 1, "insufficient": 0})
    done = client.get(f"/api/projects/{pid}/check/progress", headers=auth_headers).json()["data"]
    assert done["status"] == "done"
    assert done["percent"] == 100.0


def test_task_queue_enqueue_cancel_and_list(client, auth_headers):
    resp = client.post(
        "/api/jobs",
        headers=auth_headers,
        json={"task_type": "check_run", "payload": {"project_id": 999999, "user_id": 0}},
    )
    assert resp.status_code == 200, resp.text
    job = resp.json()["data"]
    assert job["status"] == "pending"
    assert job["attempts"] == 0

    detail = client.get(f"/api/jobs/{job['id']}", headers=auth_headers).json()["data"]
    assert detail["payload"]["project_id"] == 999999

    rows = client.get("/api/jobs", headers=auth_headers, params={"status": "pending"}).json()["data"]
    assert any(r["id"] == job["id"] for r in rows)

    cancel = client.post(f"/api/jobs/{job['id']}/cancel", headers=auth_headers)
    assert cancel.status_code == 200
    assert client.get(f"/api/jobs/{job['id']}", headers=auth_headers).json()["data"]["status"] == "cancelled"


def test_worker_claims_and_executes(client, auth_headers, monkeypatch):
    """worker 领取任务并执行注册的 handler，结果回写。"""
    from app.tasks import handlers
    from app.worker import process_one

    monkeypatch.setitem(handlers.HANDLERS, "check_run", lambda payload: {"echo": payload.get("x")})
    job = client.post(
        "/api/jobs", headers=auth_headers, json={"task_type": "check_run", "payload": {"x": 42}}
    ).json()["data"]

    handled = process_one("test-worker-1")
    assert handled == job["id"]

    detail = client.get(f"/api/jobs/{job['id']}", headers=auth_headers).json()["data"]
    assert detail["status"] == "success"
    assert detail["result"] == {"echo": 42}
    assert detail["attempts"] == 1
    assert detail["worker_id"] == "test-worker-1"


def test_worker_rejects_job_without_owner(client, auth_headers):
    """无归属（owner_user_id 为空）的任务不信任 payload.user_id，worker 拒绝执行。"""
    from app.tasks import queue
    from app.worker import process_one

    # 默认 max_attempts=3 也应直接失败（不进入重试退避）
    job = queue.enqueue("check_run", {"project_id": 0, "user_id": 1})
    assert process_one("test-worker-unowned") == job["id"]
    detail = queue.get_job(job["id"])
    assert detail["status"] == "failed"
    assert detail["attempts"] == 1
    assert detail["max_attempts"] == 3
    assert "owner_user_id" in detail["error"]


def test_task_concurrent_claim_only_once(client, auth_headers):
    """同一任务被领取后，第二个 worker 不能重复领取。"""
    from app.tasks import queue

    job = queue.enqueue("check_run", {"project_id": 1, "user_id": 1})
    first = queue.claim_next("worker-a")
    assert first is not None and first["id"] == job["id"]
    second = queue.claim_next("worker-b")
    assert second is None or second["id"] != job["id"]
    queue.complete(job["id"], {"ok": True})


def _drain_pending():
    """清理待执行任务，避免其他用例的残留任务干扰领取顺序。"""
    from app.tasks import queue

    for row in queue.list_jobs(status="pending", limit=200):
        queue.cancel(row["id"])


def test_job_stats_and_manual_retry(client, auth_headers):
    from app.tasks import queue

    _drain_pending()
    job = queue.enqueue("check_run", {"project_id": 1, "user_id": 1})
    stats = client.get("/api/jobs/stats", headers=auth_headers).json()["data"]
    assert stats["total"] >= 1
    assert stats["pending"] >= 1
    assert isinstance(stats["workers"], list)
    assert "avg_duration_ms" in stats

    assert client.post(f"/api/jobs/{job['id']}/cancel", headers=auth_headers).status_code == 200
    assert client.post(f"/api/jobs/{job['id']}/retry", headers=auth_headers).status_code == 200
    assert queue.get_job(job["id"])["status"] == "pending"
    # 不存在的任务不可重试
    assert client.post("/api/jobs/999999/retry", headers=auth_headers).status_code == 400
    queue.cancel(job["id"])


def test_reclaim_stale_requeue_and_fail(client, auth_headers):
    """僵尸任务：未超上限回到 pending，超过上限置为 failed。"""
    from datetime import timedelta

    from app.db.session import SessionLocal
    from app.models.job import TaskJob
    from app.tasks import queue

    def make_stale(job_id):
        with SessionLocal() as db:
            row = db.get(TaskJob, job_id)
            row.started_at = queue._now() - timedelta(seconds=queue.STALE_SECONDS + 10)
            db.commit()

    _drain_pending()
    job = queue.enqueue("check_run", {"project_id": 1, "user_id": 1})
    assert queue.claim_next("dead-worker")["id"] == job["id"]
    make_stale(job["id"])
    assert queue.reclaim_stale() >= 1
    data = queue.get_job(job["id"])
    assert data["status"] == "pending"
    assert data["worker_id"] == ""
    queue.cancel(job["id"])

    # 单次尝试上限：再次领取并超时后直接失败
    single = queue.enqueue("check_run", {"project_id": 1, "user_id": 1}, max_attempts=1)
    assert queue.claim_next("dead-worker-2")["id"] == single["id"]
    make_stale(single["id"])
    queue.reclaim_stale()
    failed = queue.get_job(single["id"])
    assert failed["status"] == "failed"
    assert "超时" in failed["error"]


def test_async_file_parse_and_extract(client, auth_headers):
    """文件解析/要求抽取可异步提交，由 worker 执行并回写结果。"""
    from app.tasks import queue
    from app.worker import process_one
    from tests.test_bidding import _make_pdf

    _drain_pending()
    pid = client.post("/api/projects", headers=auth_headers, json={"name": "异步任务测试项目"}).json()["data"]["id"]
    pdf = _make_pdf(["第一章 投标人须知", "★投标人须具备一级资质", "近三年类似业绩不少于3个"])
    fid = client.post(
        f"/api/projects/{pid}/files",
        headers=auth_headers,
        files={"file": ("async_tender.pdf", pdf, "application/pdf")},
    ).json()["data"]["id"]

    parse_job = client.post(f"/api/files/{fid}/parse-async", headers=auth_headers).json()["data"]
    assert parse_job["task_type"] == "file_parse"
    assert process_one("test-worker-parse") == parse_job["id"]
    parsed = client.get(f"/api/jobs/{parse_job['id']}", headers=auth_headers).json()["data"]
    assert parsed["status"] == "success"
    assert parsed["result"]["chunks"] >= 3

    extract_job = client.post(f"/api/files/{fid}/extract-async", headers=auth_headers).json()["data"]
    assert extract_job["task_type"] == "requirement_extract"
    assert process_one("test-worker-extract") == extract_job["id"]
    extracted = client.get(f"/api/jobs/{extract_job['id']}", headers=auth_headers).json()["data"]
    assert extracted["status"] == "success"
    assert extracted["result"]["count"] >= 2

    assert client.post("/api/files/999999/parse-async", headers=auth_headers).status_code == 404
    assert client.post("/api/projects/999999/drafts/generate-async", headers=auth_headers).status_code == 404
    assert queue.list_jobs(status="pending") == []
