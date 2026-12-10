"""企业资料库扩展测试（PRD F5）：基本信息/财务、人员证书、材料、到期预警、业绩时效。"""
from datetime import date, timedelta


def _headers(client):
    from tests.conftest import admin_login

    return admin_login(client)


def test_profile_upsert(client):
    headers = _headers(client)
    resp = client.get("/api/company/profile", headers=headers)
    assert resp.status_code == 200

    payload = {
        "company_name": "测试科技有限公司",
        "credit_code": "91440000TEST0001",
        "legal_person": "张三",
        "registered_capital": "5000万元",
        "established_date": "2015-06-01",
        "address": "广州市测试路 1 号",
        "employees": 120,
        "revenue_last_year": "1.2亿元",
        "total_assets": "9000万元",
        "bank_credit": "AAA",
        "remark": "测试数据",
    }
    resp = client.put("/api/company/profile", headers=headers, json=payload)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["company_name"] == "测试科技有限公司"
    assert data["employees"] == 120

    resp = client.get("/api/company/profile", headers=headers)
    assert resp.json()["data"]["credit_code"] == "91440000TEST0001"


def test_staff_cert_and_material_crud(client):
    headers = _headers(client)
    resp = client.post(
        "/api/company/staff-certs",
        headers=headers,
        json={
            "staff_name": "李四",
            "cert_name": "信息系统项目管理师",
            "cert_no": "TEST-001",
            "valid_until": "2028-12-31",
            "remark": "高级",
        },
    )
    assert resp.status_code == 200, resp.text
    staff_id = resp.json()["data"]["id"]
    rows = client.get("/api/company/staff-certs", headers=headers).json()["data"]
    assert any(r["id"] == staff_id for r in rows)

    resp = client.post(
        "/api/company/material-files",
        headers=headers,
        json={"file_name": "营业执照.pdf", "material_type": "basic", "file_path": "storage/x.pdf"},
    )
    assert resp.status_code == 200
    material_id = resp.json()["data"]["id"]
    rows = client.get("/api/company/material-files", headers=headers).json()["data"]
    assert any(r["id"] == material_id for r in rows)

    assert client.delete(f"/api/company/staff-certs/{staff_id}", headers=headers).status_code == 200
    assert client.delete(f"/api/company/material-files/{material_id}", headers=headers).status_code == 200


def test_expiring_and_performance_validity(client):
    from app.db.session import SessionLocal
    from app.models.bidding import CompanyCert, CompanyPerformance

    headers = _headers(client)
    db = SessionLocal()
    try:
        db.add(CompanyCert(cert_name="测试快到期证书", valid_until=date.today() + timedelta(days=10)))
        db.add(
            CompanyPerformance(
                project_name="近三年业绩",
                contract_amount="300万元",
                sign_date=date.today().replace(year=date.today().year - 1),
                acceptance=True,
            )
        )
        db.add(
            CompanyPerformance(
                project_name="五年前业绩",
                contract_amount="100万元",
                sign_date=date.today().replace(year=date.today().year - 5),
            )
        )
        db.commit()
    finally:
        db.close()

    resp = client.get("/api/company/expiring", headers=headers, params={"days": 90})
    assert resp.status_code == 200
    names = [i["name"] for i in resp.json()["data"]["items"]]
    assert "测试快到期证书" in names

    resp = client.get("/api/company/performances/valid", headers=headers, params={"years": 3})
    assert resp.status_code == 200
    data = resp.json()["data"]
    mapping = {i["project_name"]: i["in_range"] for i in data["items"]}
    assert mapping["近三年业绩"] is True
    assert mapping["五年前业绩"] is False
    assert data["in_range"] >= 1
