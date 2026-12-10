"""废标检查清单测试（PRD F8）：自动预检 + 确认单。"""


def _headers(client):
    from tests.conftest import admin_login

    return admin_login(client)


def test_precheck_auto_run_and_confirm(client):
    headers = _headers(client)
    pid = client.post("/api/projects", headers=headers, json={"name": "废标预检测试项目"}).json()["data"]["id"]

    from app.db.session import SessionLocal
    from app.models.bidding import CheckResult, PrecheckItem, RequirementItem

    db = SessionLocal()
    try:
        req = RequirementItem(
            project_id=pid,
            item_no="R001",
            category="formal",
            content="投标文件须加盖投标人公章并由法定代表人签字。",
            judge_type="document",
        )
        db.add(req)
        db.flush()
        db.add(CheckResult(project_id=pid, requirement_id=req.id, verdict="pass", reason="测试"))
        db.add(PrecheckItem(project_id=pid, item_name=f"响应：{req.content[:60]}"))
        db.commit()
    finally:
        db.close()

    resp = client.post(f"/api/projects/{pid}/precheck/auto-run", headers=headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["updated"] == 1
    assert data["auto_pass"] == 1

    items = client.get(f"/api/projects/{pid}/precheck", headers=headers).json()["data"]["items"]
    target = next(i for i in items if i["item_name"].startswith("响应："))
    assert target["auto_result"] == "pass"

    resp = client.post(f"/api/projects/{pid}/precheck/confirm", headers=headers)
    assert resp.status_code == 400  # 未人工勾选，不能确认

    assert client.patch(f"/api/precheck/{target['id']}", headers=headers, json={"checked": True}).status_code == 200
    resp = client.post(f"/api/projects/{pid}/precheck/confirm", headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["confirm_id"] > 0

    rows = client.get(f"/api/projects/{pid}/precheck/confirmations", headers=headers).json()["data"]
    assert len(rows) == 1
    assert rows[0]["confirmed_by"] == "admin"
