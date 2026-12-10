def test_login_ok(client):
    resp = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0
    assert body["data"]["access_token"]
    assert "admin" in body["data"]["roles"]


def test_login_wrong_password(client):
    resp = client.post("/api/auth/login", json={"username": "admin", "password": "bad"})
    assert resp.status_code == 401


def test_me_requires_token(client):
    resp = client.get("/api/auth/me")
    assert resp.status_code == 401


def test_me_with_token(client):
    from tests.conftest import admin_login

    headers = admin_login(client)
    resp = client.get("/api/auth/me", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["data"]["username"] == "admin"


def test_create_user_and_rbac(client):
    from tests.conftest import admin_login

    headers = admin_login(client)
    # 管理员创建投标专员
    resp = client.post(
        "/api/users",
        headers=headers,
        json={"username": "bidder01", "password": "pass123456", "display_name": "张三", "roles": ["bidder"]},
    )
    assert resp.status_code == 200, resp.text
    # 新用户登录
    resp = client.post("/api/auth/login", json={"username": "bidder01", "password": "pass123456"})
    assert resp.status_code == 200
    bidder_headers = {"Authorization": f"Bearer {resp.json()['data']['access_token']}"}
    # 投标专员访问管理接口应 403
    resp = client.get("/api/users", headers=bidder_headers)
    assert resp.status_code == 403


def test_project_crud_flow(client):
    from tests.conftest import admin_login

    headers = admin_login(client)
    # 创建
    resp = client.post(
        "/api/projects",
        headers=headers,
        json={"name": "测试办公楼装修项目", "tender_no": "TEST-2026-001", "region": "北京", "submit_deadline": "2026-12-30"},
    )
    assert resp.status_code == 200, resp.text
    pid = resp.json()["data"]["id"]
    # 列表
    resp = client.get("/api/projects", headers=headers, params={"keyword": "装修"})
    assert resp.status_code == 200
    assert resp.json()["data"]["total"] >= 1
    # 详情
    resp = client.get(f"/api/projects/{pid}", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["data"]["tender_no"] == "TEST-2026-001"
    # 更新
    resp = client.put(f"/api/projects/{pid}", headers=headers, json={"stage": "parsing"})
    assert resp.status_code == 200
    # 删除（软删）
    resp = client.delete(f"/api/projects/{pid}", headers=headers)
    assert resp.status_code == 200
