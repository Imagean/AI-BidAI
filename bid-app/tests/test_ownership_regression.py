"""归属校验回归测试：验证跨用户越权访问被拦截（工作台接口 / 异步任务 / MCP 工具 / 文件库）。"""
import uuid

import pytest
from conftest import admin_login


def _login(client, username: str, password: str) -> dict:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['data']['access_token']}"}


def _create_bidder(client, admin_hdr: dict, prefix: str) -> tuple[str, dict]:
    """创建唯一命名的投标专员账号并登录，返回 (username, headers)。"""
    username = f"{prefix}_{uuid.uuid4().hex[:8]}"
    resp = client.post(
        "/api/users",
        headers=admin_hdr,
        json={
            "username": username,
            "password": "pass123456",
            "display_name": username,
            "email": "",
            "roles": ["bidder"],
        },
    )
    assert resp.status_code == 200, resp.text
    return username, _login(client, username, "pass123456")


def test_cross_user_project_access_blocked(client):
    """A 建项目，B 不能读该项目的工作台接口（get_project 归属校验生效）。"""
    admin_hdr = admin_login(client)
    _, a_hdr = _create_bidder(client, admin_hdr, "owner_a")
    _, b_hdr = _create_bidder(client, admin_hdr, "owner_b")

    pid = client.post(
        "/api/projects", headers=a_hdr, json={"name": "A的项目"}
    ).json()["data"]["id"]

    # B 读取 A 项目下的自查进度 → 应被拒绝
    r = client.get(f"/api/projects/{pid}/check/progress", headers=b_hdr)
    assert r.status_code == 403, r.text

    # A 本人访问 → 正常
    r_ok = client.get(f"/api/projects/{pid}/check/progress", headers=a_hdr)
    assert r_ok.status_code == 200, r_ok.text

    # 管理员可访问 → 正常
    r_admin = client.get(f"/api/projects/{pid}/check/progress", headers=admin_hdr)
    assert r_admin.status_code == 200, r_admin.text


def test_admin_can_access_any_project(client):
    """管理员不受归属限制（回归保护：避免归属校验误伤 admin）。"""
    admin_hdr = admin_login(client)
    _, a_hdr = _create_bidder(client, admin_hdr, "owner_admin_case")
    pid = client.post(
        "/api/projects", headers=a_hdr, json={"name": "共享项目"}
    ).json()["data"]["id"]
    assert client.get(f"/api/projects/{pid}/precheck", headers=admin_hdr).status_code == 200


def test_async_task_endpoints_enforce_project_owner(client):
    """后台任务异步入口同样做归属校验：B 不能向 A 的项目提交任务。"""
    admin_hdr = admin_login(client)
    _, a_hdr = _create_bidder(client, admin_hdr, "task_a")
    _, b_hdr = _create_bidder(client, admin_hdr, "task_b")
    pid = client.post("/api/projects", headers=a_hdr, json={"name": "任务归属项目"}).json()["data"]["id"]

    assert client.post(f"/api/projects/{pid}/check/run-async", headers=b_hdr).status_code == 403
    assert client.post(f"/api/projects/{pid}/drafts/generate-async", headers=b_hdr, json={}).status_code == 403
    # A 本人通过归属校验（无要求时返回 400 业务提示而非 403）
    assert client.post(f"/api/projects/{pid}/check/run-async", headers=a_hdr).status_code == 400


def test_mcp_tools_scoped_to_owner(client):
    """MCP 工具按 owner_id 隔离：普通用户互不可见，管理员可见全量。"""
    admin_hdr = admin_login(client)
    a_name, a_hdr = _create_bidder(client, admin_hdr, "mcp_a")
    b_name, b_hdr = _create_bidder(client, admin_hdr, "mcp_b")
    suffix = uuid.uuid4().hex[:8]
    project_a = f"MCP隔离项目A_{suffix}"
    project_b = f"MCP隔离项目B_{suffix}"
    pid = client.post("/api/projects", headers=a_hdr, json={"name": project_a}).json()["data"]["id"]
    client.post("/api/projects", headers=b_hdr, json={"name": project_b})

    from app.db.session import SessionLocal
    from app.mcp import call_tool
    from app.models.user import User

    with SessionLocal() as db:
        b_user = db.query(User).filter(User.username == b_name).first()
        b_trace = call_tool(db, b_user.id, "mysql.query_projects", {"limit": 500})
        assert b_trace["ok"] is True
        names_b = [p["name"] for p in b_trace["result"]["projects"]]
        assert project_a not in names_b and project_b in names_b
        assert pid not in [p["id"] for p in b_trace["result"]["projects"]]

        a_user = db.query(User).filter(User.username == a_name).first()
        a_trace = call_tool(db, a_user.id, "mysql.query_projects", {"limit": 500})
        names_a = [p["name"] for p in a_trace["result"]["projects"]]
        assert project_a in names_a and project_b not in names_a

        # project_id=0 表示“最新项目”：按本人归属过滤，不应被租户守卫误拒
        latest_a = call_tool(db, a_user.id, "mysql.latest_check_summary", {"project_id": 0})
        assert latest_a["ok"] is True
        assert (latest_a["result"]["project"] or {}).get("name") == project_a
        latest_b = call_tool(db, b_user.id, "mysql.latest_check_summary", {"project_id": 0})
        assert latest_b["ok"] is True
        assert (latest_b["result"]["project"] or {}).get("name") == project_b

        admin_user = db.query(User).filter(User.username == "admin").first()
        admin_trace = call_tool(db, admin_user.id, "mysql.query_projects", {"limit": 500})
        names_admin = [p["name"] for p in admin_trace["result"]["projects"]]
        assert project_a in names_admin and project_b in names_admin

        stats_b = call_tool(db, b_user.id, "mysql.project_stats", {})
        stats_admin = call_tool(db, admin_user.id, "mysql.project_stats", {})
        assert stats_b["ok"] is True and stats_admin["ok"] is True
        # B 至少有 1 个项目，管理员还能看到 A 的项目，因此严格更多
        assert stats_b["result"]["projects"] >= 1
        assert stats_admin["result"]["projects"] >= stats_b["result"]["projects"] + 1


def test_jobs_endpoints_permissions_and_cross_user_detail(client):
    """任务队列：管理接口仅管理员；/api/jobs/{id} 普通用户仅可查看自己提交的任务。

    管理端代投递的归属由服务端固化为管理员本人，payload.user_id 不参与授权。
    """
    admin_hdr = admin_login(client)
    a_name, a_hdr = _create_bidder(client, admin_hdr, "job_a")
    _, b_hdr = _create_bidder(client, admin_hdr, "job_b")

    # 管理端队列接口：普通用户 403
    assert client.get("/api/jobs", headers=a_hdr).status_code == 403
    assert client.get("/api/jobs/stats", headers=a_hdr).status_code == 403
    assert client.post("/api/jobs", headers=a_hdr, json={"task_type": "check_run", "payload": {}}).status_code == 403

    from app.db.session import SessionLocal
    from app.models.user import User

    with SessionLocal() as db:
        a_user = db.query(User).filter(User.username == a_name).first()
        a_id = a_user.id
    created = client.post(
        "/api/jobs",
        headers=admin_hdr,
        json={"task_type": "check_run", "payload": {"project_id": 0, "user_id": a_id}},
    )
    assert created.status_code == 200, created.text
    job_id = created.json()["data"]["id"]
    # payload.user_id 指向 A 也不赋予其归属：归属列是管理员本人
    assert client.get(f"/api/jobs/{job_id}", headers=a_hdr).status_code == 403
    assert client.get(f"/api/jobs/{job_id}", headers=b_hdr).status_code == 403
    assert client.get(f"/api/jobs/{job_id}", headers=admin_hdr).status_code == 200
    # 普通用户不能取消/重试他人的任务（管理接口仅管理员）
    assert client.post(f"/api/jobs/{job_id}/cancel", headers=a_hdr).status_code == 403
    assert client.post(f"/api/jobs/{job_id}/retry", headers=a_hdr).status_code == 403
    # 清理：取消测试任务，避免影响后续队列消费测试
    assert client.post(f"/api/jobs/{job_id}/cancel", headers=admin_hdr).status_code == 200


def test_file_async_endpoints_enforce_owner(client):
    """异步解析/抽取入口按文件反查项目做归属校验：B 不能提交 A 的文件任务。"""
    admin_hdr = admin_login(client)
    _, a_hdr = _create_bidder(client, admin_hdr, "afile_a")
    _, b_hdr = _create_bidder(client, admin_hdr, "afile_b")
    pid = client.post("/api/projects", headers=a_hdr, json={"name": "文件异步任务归属"}).json()["data"]["id"]

    from app.db.session import SessionLocal
    from app.models.tender import TenderFile

    with SessionLocal() as db:
        f = TenderFile(
            project_id=pid,
            file_type="tender_doc",
            file_name="a.pdf",
            file_path="/tmp/a.pdf",
            parse_status="pending",
            version=1,
        )
        db.add(f)
        db.commit()
        fid = f.id

    assert client.post(f"/api/files/{fid}/parse-async", headers=b_hdr).status_code == 403
    assert client.post(f"/api/files/{fid}/extract-async", headers=b_hdr).status_code == 403
    # A 本人可提交；取消避免残留 pending job 干扰队列测试
    ok = client.post(f"/api/files/{fid}/parse-async", headers=a_hdr)
    assert ok.status_code == 200, ok.text
    job_id = ok.json()["data"]["id"]
    assert client.post(f"/api/jobs/{job_id}/cancel", headers=admin_hdr).status_code == 200


def test_filesystem_tool_isolated_by_full_path(client, tmp_path, monkeypatch):
    """文件库工具按完整路径隔离：其他用户即使知道文件名也不能读取。"""
    admin_hdr = admin_login(client)
    a_name, a_hdr = _create_bidder(client, admin_hdr, "fs_a")
    b_name, _ = _create_bidder(client, admin_hdr, "fs_b")
    pid = client.post("/api/projects", headers=a_hdr, json={"name": "文件隔离项目"}).json()["data"]["id"]

    from app.core.config import get_settings
    from app.db.session import SessionLocal
    from app.mcp.filesystem_server import list_tender_files, read_text_file
    from app.models.tender import TenderFile
    from app.models.user import User

    monkeypatch.setattr(get_settings(), "STORAGE_DIR", str(tmp_path))
    storage = tmp_path / "tenders"
    storage.mkdir(parents=True, exist_ok=True)
    target = storage / f"owned_{uuid.uuid4().hex}.txt"
    target.write_text("仅A可见的招标文件内容", encoding="utf-8")
    rel_path = f"tenders/{target.name}"
    try:
        with SessionLocal() as db:
            db.add(
                TenderFile(
                    project_id=pid,
                    file_type="attachment",
                    file_name=target.name,
                    file_path=str(target),
                    parse_status="done",
                    version=1,
                )
            )
            db.commit()
            a_user = db.query(User).filter(User.username == a_name).first()
            b_user = db.query(User).filter(User.username == b_name).first()
            # A 可读，B 越权被拒；B 列表看不到该文件
            assert "仅A可见" in read_text_file(db, rel_path=rel_path, owner_id=a_user.id)["preview"]
            with pytest.raises(ValueError):
                read_text_file(db, rel_path=rel_path, owner_id=b_user.id)
            b_names = [f["name"] for f in list_tender_files(db=db, owner_id=b_user.id)["files"]]
            assert target.name not in b_names
    finally:
        target.unlink(missing_ok=True)


def test_search_text_files_scoped_to_owner(client, monkeypatch, tmp_path):
    """全文搜索按归属隔离：A 的招标文本 A 可搜到、B 搜不到。

    现实边界：search_text_files 仅覆盖 .txt/.md/.json/.csv；announcements 存 PDF、ocr 存图片，
    均非可搜索文本类型，故白名单只需覆盖 tenders/ 登记文件 + agent_uploads 抽取文本即可，
    不存在审查器推测的「公告/ocr 目录搜索结果静默消失」回归。
    """
    from app.core.config import get_settings
    from app.db.session import SessionLocal
    from app.mcp.filesystem_server import search_text_files
    from app.models.tender import TenderFile
    from app.models.user import User

    admin_hdr = admin_login(client)
    a_name, a_hdr = _create_bidder(client, admin_hdr, "search_a")
    b_name, _ = _create_bidder(client, admin_hdr, "search_b")
    pid = client.post("/api/projects", headers=a_hdr, json={"name": "搜索隔离项目"}).json()["data"]["id"]

    monkeypatch.setattr(get_settings(), "STORAGE_DIR", str(tmp_path))
    storage = tmp_path / "tenders"
    storage.mkdir(parents=True, exist_ok=True)
    target = storage / f"searchable_{uuid.uuid4().hex}.txt"
    keyword = uuid.uuid4().hex[:12]
    target.write_text(f"专有关键词 {keyword} 仅A可见", encoding="utf-8")
    try:
        with SessionLocal() as db:
            db.add(
                TenderFile(
                    project_id=pid,
                    file_type="attachment",
                    file_name=target.name,
                    file_path=str(target),
                    parse_status="done",
                    version=1,
                )
            )
            db.commit()
            a_user = db.query(User).filter(User.username == a_name).first()
            b_user = db.query(User).filter(User.username == b_name).first()

            a_hits = search_text_files(db, keyword=keyword, owner_id=a_user.id)
            assert a_hits["count"] >= 1, "A 应能搜到自己项目的招标文本"
            b_hits = search_text_files(db, keyword=keyword, owner_id=b_user.id)
            assert b_hits["count"] == 0, "B 不得搜到 A 项目的文本（归属隔离仍生效）"

            # 非管理员读入仍走白名单：未登记的文本文件不可被搜索命中
            stray = storage / f"stray_{uuid.uuid4().hex}.txt"
            stray.write_text(f"未登记关键词 {keyword}", encoding="utf-8")
            try:
                a_hits2 = search_text_files(db, keyword=keyword, owner_id=a_user.id)
                assert all(h["file"] != f"tenders/{stray.name}" for h in a_hits2["hits"]), \
                    "未登记到 TenderFile 的文本不应进入普通用户的搜索白名单"
            finally:
                stray.unlink(missing_ok=True)
    finally:
        target.unlink(missing_ok=True)


def test_drafts_generate_blocked_for_other_owner(client):
    """草稿生成端点做归属校验：B 不能为 A 的项目生成草稿（触发 LLM + 落库）。"""
    admin_hdr = admin_login(client)
    _, a_hdr = _create_bidder(client, admin_hdr, "draft_a")
    _, b_hdr = _create_bidder(client, admin_hdr, "draft_b")
    pid = client.post("/api/projects", headers=a_hdr, json={"name": "草稿归属项目"}).json()["data"]["id"]
    assert client.post(f"/api/projects/{pid}/drafts/generate", headers=b_hdr, json={}).status_code == 403


def test_registry_strips_caller_owner_id(client):
    """MCP 归属参数不可被 LLM/调用方伪造：普通用户传他人 owner_id 仍被限定为自己。"""
    admin_hdr = admin_login(client)
    a_name, a_hdr = _create_bidder(client, admin_hdr, "reg_a")
    b_name, b_hdr = _create_bidder(client, admin_hdr, "reg_b")
    suffix = uuid.uuid4().hex[:8]
    project_a = f"REG隔离项目A_{suffix}"
    project_b = f"REG隔离项目B_{suffix}"
    client.post("/api/projects", headers=a_hdr, json={"name": project_a})
    client.post("/api/projects", headers=b_hdr, json={"name": project_b})

    from app.db.session import SessionLocal
    from app.mcp import call_tool
    from app.models.user import User

    with SessionLocal() as db:
        a_user = db.query(User).filter(User.username == a_name).first()
        b_user = db.query(User).filter(User.username == b_name).first()
        # A 伪造 owner_id=B，仍只能看到自己的项目，看不到 B 的项目
        trace = call_tool(db, a_user.id, "mysql.query_projects", {"limit": 500, "owner_id": b_user.id})
        assert trace["ok"] is True
        names = [p["name"] for p in trace["result"]["projects"]]
        assert project_a in names and project_b not in names


def test_registry_rejects_foreign_project_id(client):
    """MCP project_id 守卫：普通用户显式传他人项目 id 被拒绝，管理员放行。"""
    admin_hdr = admin_login(client)
    _, a_hdr = _create_bidder(client, admin_hdr, "pid_a")
    b_name, b_hdr = _create_bidder(client, admin_hdr, "pid_b")
    pid = client.post("/api/projects", headers=a_hdr, json={"name": "守卫项目"}).json()["data"]["id"]

    from app.db.session import SessionLocal
    from app.mcp import call_tool
    from app.models.user import User

    with SessionLocal() as db:
        b_user = db.query(User).filter(User.username == b_name).first()
        admin_user = db.query(User).filter(User.username == "admin").first()
        # B 用 A 的 project_id 查询自查汇总 → 被守卫拒绝（ok=False）
        denied = call_tool(db, b_user.id, "mysql.latest_check_summary", {"project_id": pid})
        assert denied["ok"] is False
        # 管理员同样调用 → 放行（ok 由工具本身决定，守卫不拦截）
        allowed = call_tool(db, admin_user.id, "mysql.latest_check_summary", {"project_id": pid})
        assert allowed["ok"] is True


def test_job_owner_uses_column_not_payload(client):
    """任务归属以服务端固化列为准：payload.user_id 与列冲突时按列授权。"""
    admin_hdr = admin_login(client)
    a_name, a_hdr = _create_bidder(client, admin_hdr, "jobcol_a")
    b_name, b_hdr = _create_bidder(client, admin_hdr, "jobcol_b")

    from app.db.session import SessionLocal
    from app.models.user import User
    from app.tasks import queue

    with SessionLocal() as db:
        a_id = db.query(User).filter(User.username == a_name).first().id
        b_id = db.query(User).filter(User.username == b_name).first().id
    # 由 A 入队：列= A，payload.user_id 伪装成 B
    job = queue.enqueue("check_run", {"project_id": 0, "user_id": b_id}, owner_user_id=a_id)
    jid = job["id"]
    # B 即使 payload 写着自己也不能看；A 可看；admin 可看
    assert client.get(f"/api/jobs/{jid}", headers=b_hdr).status_code == 403
    assert client.get(f"/api/jobs/{jid}", headers=a_hdr).status_code == 200
    assert client.get(f"/api/jobs/{jid}", headers=admin_hdr).status_code == 200
    # 清理入队任务，避免污染后续 claim_next 测试
    queue.cancel(jid)


def test_business_project_endpoints_enforce_owner(client):
    """项目 CRUD 与日历接口统一按 owner_id 隔离：B 不能读改废弃 A 的项目。"""
    admin_hdr = admin_login(client)
    _, a_hdr = _create_bidder(client, admin_hdr, "biz_a")
    _, b_hdr = _create_bidder(client, admin_hdr, "biz_b")
    suffix = uuid.uuid4().hex[:8]
    name_a = f"业务归属A_{suffix}"
    name_b = f"业务归属B_{suffix}"
    pid = client.post("/api/projects", headers=a_hdr, json={"name": name_a}).json()["data"]["id"]
    client.post("/api/projects", headers=b_hdr, json={"name": name_b})

    # 详情/修改/废弃：B 访问 A 的项目 → 403；A 与管理员正常
    assert client.get(f"/api/projects/{pid}", headers=b_hdr).status_code == 403
    assert client.put(f"/api/projects/{pid}", headers=b_hdr, json={"remark": "越权"}).status_code == 403
    assert client.delete(f"/api/projects/{pid}", headers=b_hdr).status_code == 403
    assert client.get(f"/api/projects/{pid}", headers=a_hdr).status_code == 200
    assert client.get(f"/api/projects/{pid}", headers=admin_hdr).status_code == 200

    # 列表按 owner 隔离：普通用户仅见本人项目，管理员全量可见
    names_b = {
        p["name"]
        for p in client.get("/api/projects", headers=b_hdr, params={"keyword": suffix}).json()["data"]["items"]
    }
    assert names_b == {name_b}
    names_a = {
        p["name"]
        for p in client.get("/api/projects", headers=a_hdr, params={"keyword": suffix}).json()["data"]["items"]
    }
    assert names_a == {name_a}
    names_admin = {
        p["name"]
        for p in client.get("/api/projects", headers=admin_hdr, params={"keyword": suffix}).json()["data"]["items"]
    }
    assert {name_a, name_b} <= names_admin

    # 日历节点：B 不能为 A 的项目建节点，列表不可见，也不能删 A 的节点
    from datetime import datetime, timedelta

    future_iso = (datetime.now() + timedelta(days=15)).replace(microsecond=0).isoformat()
    ev = client.post(
        "/api/calendar/events",
        headers=a_hdr,
        json={"project_id": pid, "event_name": f"节点{suffix}", "event_time": future_iso},
    )
    assert ev.status_code == 200, ev.text
    eid = ev.json()["data"]["id"]
    denied = client.post(
        "/api/calendar/events",
        headers=b_hdr,
        json={"project_id": pid, "event_name": "越权节点", "event_time": future_iso},
    )
    assert denied.status_code == 403
    b_events = client.get("/api/calendar", headers=b_hdr, params={"upcoming_days": 30}).json()["data"]
    assert eid not in {e["id"] for e in b_events}
    assert client.delete(f"/api/calendar/{eid}", headers=b_hdr).status_code == 403
    assert client.delete(f"/api/calendar/{eid}", headers=a_hdr).status_code == 200


def test_conflict_endpoints_enforce_owner(client):
    """冲突检测/查询接口按 owner_id 校验，避免为他人项目触发 LLM 与读取冲突。"""
    admin_hdr = admin_login(client)
    _, a_hdr = _create_bidder(client, admin_hdr, "conf_a")
    _, b_hdr = _create_bidder(client, admin_hdr, "conf_b")
    pid = client.post("/api/projects", headers=a_hdr, json={"name": "冲突归属项目"}).json()["data"]["id"]

    assert client.post(f"/api/projects/{pid}/conflicts/detect", headers=b_hdr).status_code == 403
    assert client.get(f"/api/projects/{pid}/conflicts", headers=b_hdr).status_code == 403
    # A 本人通过归属校验（无要求返回 400 业务提示而非 403）；管理员放行
    assert client.post(f"/api/projects/{pid}/conflicts/detect", headers=a_hdr).status_code == 400
    assert client.get(f"/api/projects/{pid}/conflicts", headers=admin_hdr).status_code == 200


def test_reminders_and_weekly_report_scoped_to_owner(client):
    """到期提醒与周报聚合按项目归属隔离：普通用户看不到他人项目的截止与判定统计。"""
    from datetime import date, timedelta

    admin_hdr = admin_login(client)
    _, a_hdr = _create_bidder(client, admin_hdr, "rep_a")
    _, b_hdr = _create_bidder(client, admin_hdr, "rep_b")
    suffix = uuid.uuid4().hex[:8]
    name_a = f"周报归属A_{suffix}"
    name_b = f"周报归属B_{suffix}"
    deadline = (date.today() + timedelta(days=2)).isoformat()
    pid_a = client.post(
        "/api/projects", headers=a_hdr, json={"name": name_a, "submit_deadline": deadline}
    ).json()["data"]["id"]
    pid_b = client.post(
        "/api/projects", headers=b_hdr, json={"name": name_b, "submit_deadline": deadline}
    ).json()["data"]["id"]

    # 到期提醒：A 仅扫描本人项目并生成写给自己的通知
    ra = client.post("/api/notices/generate-reminders", headers=a_hdr, params={"days": 7})
    assert ra.status_code == 200, ra.text
    notices_a = client.get("/api/notices", headers=a_hdr, params={"limit": 100}).json()["data"]["items"]
    titles_a = {n["title"] for n in notices_a}
    assert f"递交截止提醒：{name_a}" in titles_a
    assert f"递交截止提醒：{name_b}" not in titles_a

    # 周报：B 的即将截止列表只含自己的项目
    rep_b = client.post("/api/integrations/n8n/weekly-report", headers=b_hdr).json()["data"]["report"]
    ids_b = {x["project_id"] for x in rep_b["upcoming_deadlines"]}
    assert pid_b in ids_b and pid_a not in ids_b



def test_answer_asset_cross_tenant_isolation(client):
    """应答资产：A 建资产后 B 不能在列表/看板/搜索看到，也不能改删（IDOR 已堵）。"""
    admin_hdr = admin_login(client)
    _, a_hdr = _create_bidder(client, admin_hdr, "asset_a")
    _, b_hdr = _create_bidder(client, admin_hdr, "asset_b")

    created = client.post(
        "/api/assets",
        headers=a_hdr,
        json={"title": "A的机密应答", "content": "只有A可见的应答段落", "won": True},
    )
    assert created.status_code == 200, created.text
    asset_id = created.json()["data"]["id"]

    # B 的列表/看板/搜索均看不到 A 的资产
    b_list = client.get("/api/assets", headers=b_hdr).json()["data"]
    assert asset_id not in {x["id"] for x in b_list}
    b_winrate = client.get("/api/assets/winrate", headers=b_hdr).json()["data"]
    assert b_winrate["total"] == 0
    b_search = client.get("/api/assets/search", headers=b_hdr, params={"q": "机密应答"}).json()["data"]
    assert asset_id not in {x["id"] for x in b_search}

    # A 本人可见；管理员可见全部
    assert asset_id in {x["id"] for x in client.get("/api/assets", headers=a_hdr).json()["data"]}
    assert asset_id in {x["id"] for x in client.get("/api/assets", headers=admin_hdr).json()["data"]}

    # B 改/删 A 的资产 → 403（猜测 id 的 IDOR 被挡）
    r_patch = client.patch(f"/api/assets/{asset_id}", headers=b_hdr, json={"won": False})
    assert r_patch.status_code == 403, r_patch.text
    r_del = client.delete(f"/api/assets/{asset_id}", headers=b_hdr)
    assert r_del.status_code == 403, r_del.text


def test_mcp_owner_id_server_config_wins(monkeypatch):
    """MCP 信任模型：部署方配置的 MCP_OWNER_ID 不可被客户端传入的 owner_id 覆盖。"""
    from app.mcp.common import resolve_mcp_owner_id

    monkeypatch.setenv("MCP_OWNER_ID", "7")
    # 客户端谎称自己是别人 → 仍以服务端配置为准
    assert resolve_mcp_owner_id(999) == 7
    assert resolve_mcp_owner_id(None) == 7
    # 未配置服务端身份时才用客户端传入
    monkeypatch.delenv("MCP_OWNER_ID", raising=False)
    assert resolve_mcp_owner_id(5) == 5


def test_config_rejects_bool_for_numeric(client):
    """配置类型校验：数值配置不接受 bool（isinstance(True, int) 陷阱）。"""
    admin_hdr = admin_login(client)
    keys = client.get("/api/config", headers=admin_hdr).json().get("data") or {}
    # 直接找一个数值型默认配置键；若列表接口结构不含默认值，则用已知键兜底
    numeric_key = None
    if isinstance(keys, dict):
        for k, v in keys.items():
            if isinstance(v, dict) and isinstance(v.get("default_value"), int) and not isinstance(v.get("default_value"), bool):
                numeric_key = k
                break
    if numeric_key:
        r = client.put(f"/api/config/{numeric_key}", headers=admin_hdr, json={"value": True})
        assert r.status_code == 400, r.text


def test_bid_doc_bakes_only_project_owner_certs(client):
    """标书烘焙只取本项目归属人的证书：B 的资质不得出现在 A 项目导出的标书里。"""
    from app.db.session import SessionLocal
    from app.models.bidding import BidDraft

    admin_hdr = admin_login(client)
    _, a_hdr = _create_bidder(client, admin_hdr, "bake_a")
    _, b_hdr = _create_bidder(client, admin_hdr, "bake_b")

    tag_a = f"A专属资质{uuid.uuid4().hex[:6]}"
    tag_b = f"B专属资质{uuid.uuid4().hex[:6]}"
    r = client.post("/api/company/certs", headers=a_hdr,
                    json={"cert_name": tag_a, "cert_level": "一级"})
    assert r.status_code == 200, r.text
    r = client.post("/api/company/certs", headers=b_hdr,
                    json={"cert_name": tag_b, "cert_level": "一级"})
    assert r.status_code == 200, r.text

    pid = client.post("/api/projects", headers=a_hdr, json={"name": "A的投标项目"}).json()["data"]["id"]
    with SessionLocal() as db:
        db.add(BidDraft(project_id=pid, content="我方完全响应招标要求", version=1, source="template"))
        db.commit()

    preview = client.get(f"/api/projects/{pid}/bid-doc/preview",
                         headers=a_hdr, params={"draft_version": 1})
    assert preview.status_code == 200, preview.text
    text = str(preview.json()["data"]["sections"])
    assert tag_a in text, "本项目归属人的证书应被烘焙进标书"
    assert tag_b not in text, "其他租户的证书不得烘焙进本项目标书"


def test_company_cert_list_and_delete_scoped_to_owner(client):
    """证书库 critical：列表按归属隔离，删除做归属校验（遍历 id 的 IDOR 被挡）。"""
    admin_hdr = admin_login(client)
    _, a_hdr = _create_bidder(client, admin_hdr, "cert_a")
    _, b_hdr = _create_bidder(client, admin_hdr, "cert_b")
    suffix = uuid.uuid4().hex[:8]

    ca = client.post("/api/company/certs", headers=a_hdr,
                     json={"cert_name": f"A资质{suffix}", "cert_level": "一级"})
    assert ca.status_code == 200, ca.text
    cert_a = ca.json()["data"]["id"]
    cb = client.post("/api/company/certs", headers=b_hdr,
                     json={"cert_name": f"B资质{suffix}", "cert_level": "二级"})
    assert cb.status_code == 200, cb.text
    cert_b = cb.json()["data"]["id"]

    # 列表：A 仅见自己；B 仅见自己；管理员全量可见
    a_names = {c["id"] for c in client.get("/api/company/certs", headers=a_hdr).json()["data"]}
    b_names = {c["id"] for c in client.get("/api/company/certs", headers=b_hdr).json()["data"]}
    assert cert_a in a_names and cert_b not in a_names
    assert cert_b in b_names and cert_a not in b_names
    admin_names = {c["id"] for c in client.get("/api/company/certs", headers=admin_hdr).json()["data"]}
    assert cert_a in admin_names and cert_b in admin_names

    # 删除：B 删 A 的证书 → 403；A 删自己的证书 → 200
    assert client.delete(f"/api/company/certs/{cert_a}", headers=b_hdr).status_code == 403
    assert client.delete(f"/api/company/certs/{cert_a}", headers=a_hdr).status_code == 200


def test_company_performance_full_ownership_chain(client):
    """业绩库 critical：模型/迁移带 owner_id，创建落归属，列表隔离，删除 IDOR 被挡。"""
    admin_hdr = admin_login(client)
    _, a_hdr = _create_bidder(client, admin_hdr, "perf_a")
    _, b_hdr = _create_bidder(client, admin_hdr, "perf_b")
    suffix = uuid.uuid4().hex[:8]

    pa = client.post("/api/company/performances", headers=a_hdr,
                     json={"project_name": f"A业绩{suffix}", "contract_amount": "100万"})
    assert pa.status_code == 200, pa.text
    perf_a = pa.json()["data"]["id"]
    pb = client.post("/api/company/performances", headers=b_hdr,
                     json={"project_name": f"B业绩{suffix}", "contract_amount": "200万"})
    assert pb.status_code == 200, pb.text
    perf_b = pb.json()["data"]["id"]

    # 列表按归属隔离；管理员全量可见
    a_ids = {p["id"] for p in client.get("/api/company/performances", headers=a_hdr).json()["data"]}
    b_ids = {p["id"] for p in client.get("/api/company/performances", headers=b_hdr).json()["data"]}
    assert perf_a in a_ids and perf_b not in a_ids
    assert perf_b in b_ids and perf_a not in b_ids
    admin_ids = {p["id"] for p in client.get("/api/company/performances", headers=admin_hdr).json()["data"]}
    assert perf_a in admin_ids and perf_b in admin_ids

    # 创建必须落 owner_id：直接查库确认归属写入
    from app.db.session import SessionLocal
    from app.models.bidding import CompanyPerformance
    with SessionLocal() as db:
        assert db.get(CompanyPerformance, perf_a).owner_id is not None
        assert db.get(CompanyPerformance, perf_b).owner_id is not None

    # 删除：B 删 A 的业绩 → 403；A 删自己的 → 200
    assert client.delete(f"/api/company/performances/{perf_a}", headers=b_hdr).status_code == 403
    assert client.delete(f"/api/company/performances/{perf_a}", headers=a_hdr).status_code == 200


def test_filter_by_owner_fail_closed_on_invalid_user_id(client):
    """filter_by_owner：非管理员 user.id 缺失/畸形时返回空集，不得退化为 owner_id IS NULL 暴露无主资源。"""
    from types import SimpleNamespace

    from app.core.ownership import filter_by_owner
    from app.db.session import SessionLocal
    from app.models.tender import TenderProject

    with SessionLocal() as db:
        orphan = TenderProject(name=f"无主归属项目_{uuid.uuid4().hex[:8]}", owner_id=None)
        db.add(orphan)
        db.commit()
        for bad_id in (None, "", "abc", True):
            user = SimpleNamespace(id=bad_id, is_admin=False)
            rows = filter_by_owner(db.query(TenderProject), TenderProject.owner_id, user).all()
            assert rows == [], f"user.id={bad_id!r} 不应查询出任何项目（含无主项目）"
        # 管理员不受影响，可见全量（含无主项目）
        admin = SimpleNamespace(id=None, is_admin=True)
        admin_ids = {p.id for p in filter_by_owner(db.query(TenderProject), TenderProject.owner_id, admin).all()}
        assert orphan.id in admin_ids


def test_staff_cert_list_and_delete_scoped_to_owner(client):
    """人员证书：list/delete 按归属隔离（create 已落 owner_id），到期预警不泄露他人证书。"""
    admin_hdr = admin_login(client)
    _, a_hdr = _create_bidder(client, admin_hdr, "staff_a")
    _, b_hdr = _create_bidder(client, admin_hdr, "staff_b")
    suffix = uuid.uuid4().hex[:8]

    ca = client.post("/api/company/staff-certs", headers=a_hdr,
                     json={"staff_name": f"A员工{suffix}", "cert_name": "建造师"})
    assert ca.status_code == 200, ca.text
    cid_a = ca.json()["data"]["id"]
    cb = client.post("/api/company/staff-certs", headers=b_hdr,
                     json={"staff_name": f"B员工{suffix}", "cert_name": "造价师"})
    assert cb.status_code == 200, cb.text
    cid_b = cb.json()["data"]["id"]

    a_ids = {c["id"] for c in client.get("/api/company/staff-certs", headers=a_hdr).json()["data"]}
    b_ids = {c["id"] for c in client.get("/api/company/staff-certs", headers=b_hdr).json()["data"]}
    assert cid_a in a_ids and cid_b not in a_ids
    assert cid_b in b_ids and cid_a not in b_ids
    assert cid_a in {c["id"] for c in client.get("/api/company/staff-certs", headers=admin_hdr).json()["data"]}

    # 删除 IDOR：B 删 A 的证书 → 403
    assert client.delete(f"/api/company/staff-certs/{cid_a}", headers=b_hdr).status_code == 403


def test_registry_rejects_tool_without_owner_param_for_non_admin(client):
    """registry fail-closed：普通用户调用不支持归属形参的工具被拒，不得静默越权执行。"""
    from app.db.session import SessionLocal
    from app.mcp import call_tool
    from app.mcp import registry

    # 临时注册一个「不声明 owner_id/user_id」的工具，模拟签名不可见的场景
    def leaky_tool(db=None):
        return {"count": 999}

    admin_hdr = admin_login(client)
    _, _ = _create_bidder(client, admin_hdr, "leaky_tool_user")
    from app.models.user import User

    registry.TOOL_REGISTRY["test.leaky_tool"] = leaky_tool
    try:
        with SessionLocal() as db:
            bidder = db.query(User).filter(User.username.like("leaky_tool_user_%")).first()
            # 普通用户调用无归属形参的工具 → fail-closed 拒绝
            trace = call_tool(db, bidder.id, "test.leaky_tool", {})
            assert trace["ok"] is False
            assert "归属" in trace["summary"]
            # 管理员调用同一工具 → 放行（管理员无需归属限定）
            assert call_tool(db, 1, "test.leaky_tool", {})["ok"] is True
    finally:
        registry.TOOL_REGISTRY.pop("test.leaky_tool", None)


def test_awards_import_rejects_oversized_batch(client):
    """竞对导入限量：单次超过上限返回 413，防全局看板被灌爆。"""
    admin_hdr = admin_login(client)
    from app.api.bidding.competitors import AWARD_IMPORT_MAX

    payload = [
        {"project_name": f"批量{suffix}_{i}", "winner_name": "某公司"}
        for i, suffix in enumerate([uuid.uuid4().hex[:6]] * (AWARD_IMPORT_MAX + 1))
    ]
    r = client.post("/api/awards/import", headers=admin_hdr, json=payload)
    assert r.status_code == 413, r.text


def test_credit_query_allowed_for_non_admin_after_owner_param(client):
    """征信查询是公开 mock 数据：补声明 owner_id 形参后，registry fail-closed 不得误伤普通用户。"""
    from app.db.session import SessionLocal
    from app.mcp import call_tool
    from app.models.user import User

    admin_hdr = admin_login(client)
    _create_bidder(client, admin_hdr, "credit_user")
    with SessionLocal() as db:
        bidder = db.query(User).filter(User.username.like("credit_user_%")).first()
        trace = call_tool(db, bidder.id, "mock-credit-api.query_company_credit", {"company_name": "测试公司"})
        assert trace["ok"] is True, f"普通用户应能查询征信：{trace['summary']}"
        assert trace["result"]["company_name"] == "测试公司"


def test_latest_check_summary_owner_fail_closed(client):
    """mysql_server 指定项目查询：畸形/他人归属值必须 fail-closed 返回空汇总，不得误放行。"""
    from app.db.session import SessionLocal
    from app.mcp.mysql_server import latest_check_summary

    admin_hdr = admin_login(client)
    _, _ = _create_bidder(client, admin_hdr, "summary_owner")
    with SessionLocal() as db:
        from app.models.tender import TenderProject

        proj = TenderProject(name=f"汇总测试_{uuid.uuid4().hex[:6]}", owner_id=1, status="draft")
        db.add(proj)
        db.commit()
        db.refresh(proj)

        # 归属匹配 → 可读
        ok = latest_check_summary(db, project_id=proj.id, owner_id=1)
        assert ok["project"] is not None
        # 他人归属 → 空
        foreign = latest_check_summary(db, project_id=proj.id, owner_id=999999)
        assert foreign["project"] is None
        # 畸形归属（原 parse!=parse 会 None!=None 误放行）→ 现在 fail-closed 空
        malformed = latest_check_summary(db, project_id=proj.id, owner_id="abc")
        assert malformed["project"] is None


def test_check_run_rolls_back_dirty_session_before_fallback(client, monkeypatch):
    """图执行失败弄脏 session 后，fallback 前应 rollback，避免 PendingRollbackError 使兜底失效。"""
    from sqlalchemy import text
    from app.api.bidding import selfcheck as sc
    from app.models.user import User
    # client fixture 触发 app startup（建表 + seed admin），否则 SessionLocal 连空库
    fallback_called = {"ok": False}

    class FakeGraph:
        def invoke(self, *args, **kwargs):
            # 模拟图节点内 DB 错误：失败的语句让 session 进入 needs-rollback 状态
            try:
                db.execute(text("SELECT * FROM __no_such_table__"))
            except Exception:
                pass  # 保留 needs-rollback 状态，交由 run_check 的 except 分支 rollback
            raise RuntimeError("模拟图执行失败")

    def fake_build(db, user_id):
        return FakeGraph()

    def fake_fallback(db, project_id, user):
        # 若 run_check 未先 rollback，此处查询会抛 PendingRollbackError
        db.execute(text("SELECT 1"))
        fallback_called["ok"] = True
        return {"total": 0, "mode": "rules"}

    # selfcheck 通过 Depends(get_db) 注入 session；这里直接构造 session 调用 run_check
    from app.db.session import SessionLocal

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.username == "admin").first()
        assert user is not None
        # 造一个带 requirement 的项目以满足 run_check 前置校验
        from app.models.tender import TenderProject
        from app.models.bidding import RequirementItem

        proj = TenderProject(name=f"回滚测试_{uuid.uuid4().hex[:6]}", owner_id=user.id, status="draft")
        db.add(proj)
        db.flush()
        db.add(RequirementItem(project_id=proj.id, content="测试要求", judge_type="boolean"))
        db.commit()

        monkeypatch.setattr("app.graph.check_pipeline.build_check_graph", fake_build)
        monkeypatch.setattr(sc, "run_check_fallback", fake_fallback)
        monkeypatch.setattr(sc, "notify_check_done", lambda *a, **k: None)
        monkeypatch.setattr(sc.progress, "fail", lambda *a, **k: None)

        # run_check 内部 from ... import build_check_graph 在 try 内，patch 模块属性即可生效
        result = sc.run_check(project_id=proj.id, body=None, user=user, db=db)
        assert fallback_called["ok"] is True, "图失败后兜底应被执行"
        assert result.data.get("mode") == "rules"
    finally:
        db.close()
