import io

from openpyxl import Workbook


def _make_xlsx(rows: list[list]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(["标题*", "来源", "地区", "行业", "预算", "发布日期", "截止日期", "摘要"])
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_download_template(client):
    from tests.conftest import admin_login

    headers = admin_login(client)
    resp = client.get("/api/announcements/import-template", headers=headers)
    assert resp.status_code == 200
    assert len(resp.content) > 100  # 合法 xlsx 二进制


def test_excel_import_batch_and_dedupe(client):
    from tests.conftest import admin_login

    headers = admin_login(client)
    content = _make_xlsx(
        [
            ["测试公告A-办公楼装修招标", "测试省采购网", "江苏", "工程", "500万元", "2026-12-01", "2026-12-20", "测试摘要A"],
            ["测试公告B-设备采购招标", "测试市交易中心", "浙江", "货物", "80万元", "2026-12-02", "2026-12-25", "测试摘要B"],
            [None, "缺标题行", "", "", "", None, None, ""],  # 应跳过
        ]
    )
    resp = client.post(
        "/api/announcements/import-excel",
        headers=headers,
        files={"file": ("batch.xlsx", content, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["imported"] == 2
    assert data["skipped"] == 1

    # 重复导入：两条重复 + 一条缺标题，共跳过 3 条
    resp = client.post(
        "/api/announcements/import-excel",
        headers=headers,
        files={"file": ("batch.xlsx", content, "application/octet-stream")},
    )
    assert resp.status_code == 200
    assert resp.json()["data"]["imported"] == 0
    assert resp.json()["data"]["skipped"] == 3


def test_pdf_import_and_convert_to_project(client):
    from tests.conftest import admin_login

    headers = admin_login(client)
    resp = client.post(
        "/api/announcements/import-pdf",
        headers=headers,
        files={"file": ("notice.pdf", b"%PDF-1.4 fake-content", "application/pdf")},
        data={"title": "测试公告C-转为项目", "source": "测试平台", "region": "广东", "budget": "120万元", "deadline": "2026-12-31"},
    )
    assert resp.status_code == 200, resp.text
    ann_id = resp.json()["data"]["id"]

    # 详情
    resp = client.get(f"/api/announcements/{ann_id}", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["data"]["budget"] == "120万元"

    # 转项目
    resp = client.post(f"/api/announcements/{ann_id}/to-project", headers=headers)
    assert resp.status_code == 200, resp.text
    project_id = resp.json()["data"]["project_id"]

    # 项目已创建且含截止节点日历
    resp = client.get(f"/api/projects/{project_id}", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["data"]["status"] == "following"

    # 重复转换应被拒绝
    resp = client.post(f"/api/announcements/{ann_id}/to-project", headers=headers)
    assert resp.status_code == 400


def test_import_requires_auth(client):
    resp = client.post("/api/announcements/import-excel", files={"file": ("a.xlsx", b"x", "application/octet-stream")})
    assert resp.status_code == 401
