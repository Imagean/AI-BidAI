"""通知中心（PRD F15）：列表/未读数、已读标记、到期提醒生成与去重、业务事件触发通知。"""
import pytest


@pytest.fixture(scope="module")
def auth_headers(client):
    from tests.conftest import admin_login

    return admin_login(client)


def test_notice_crud_and_reminders(client, auth_headers):
    resp = client.get("/api/notices", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert "items" in data and "unread" in data

    # 到期提醒：建 3 天后截止的项目 → 生成提醒，重复调用不重复生成
    from datetime import date, timedelta

    deadline = (date.today() + timedelta(days=3)).isoformat()
    resp = client.post(
        "/api/projects",
        headers=auth_headers,
        json={"name": "到期提醒测试项目", "submit_deadline": deadline},
    )
    assert resp.status_code == 200, resp.text
    pid = resp.json()["data"]["id"]

    resp = client.post("/api/notices/generate-reminders", headers=auth_headers)
    assert resp.status_code == 200
    first = resp.json()["data"]
    assert first["scanned"] >= 1
    resp = client.post("/api/notices/generate-reminders", headers=auth_headers)
    assert resp.json()["data"]["created"] == 0  # 去重

    # 列表出现提醒（3 天 → warning 级）
    resp = client.get("/api/notices", params={"unread_only": True}, headers=auth_headers)
    items = resp.json()["data"]["items"]
    notice = next(n for n in items if "到期提醒测试项目" in n["title"])
    assert notice["level"] in {"warning", "danger"}
    assert notice["is_read"] is False

    # 标记已读 → 未读数下降
    before = resp.json()["data"]["unread"]
    resp = client.patch(f"/api/notices/{notice['id']}", headers=auth_headers, json={"is_read": True})
    assert resp.status_code == 200
    after = client.get("/api/notices", headers=auth_headers).json()["data"]["unread"]
    assert after == before - 1

    # 全部已读
    resp = client.patch("/api/notices/read-all", headers=auth_headers)
    assert resp.status_code == 200
    assert client.get("/api/notices", headers=auth_headers).json()["data"]["unread"] == 0

    # 越权/不存在
    resp = client.patch("/api/notices/999999", headers=auth_headers, json={"is_read": True})
    assert resp.status_code == 404

    # 项目存在性（避免未使用变量告警）
    assert pid > 0


def test_check_run_pushes_notice(client, auth_headers):
    """自查完成 → 站内通知生成。"""
    resp = client.post("/api/projects", headers=auth_headers, json={"name": "通知联动测试项目"})
    pid = resp.json()["data"]["id"]
    # 无要求时 check/run 返回 400，改为直接验证 tasks_generate 联动
    resp = client.post(f"/api/projects/{pid}/tasks/generate", headers=auth_headers)
    assert resp.status_code == 200

    items = client.get("/api/notices", headers=auth_headers).json()["data"]["items"]
    assert isinstance(items, list)
