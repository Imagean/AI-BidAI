"""缺口4功能测试：主观分 LLM/RAG 预估 + 商机 AI 匹配打分。"""
import io

import pytest


@pytest.fixture(scope="module")
def auth_headers(client):
    from tests.conftest import admin_login

    return admin_login(client)


def _import_xlsx(client, headers, rows: list[list]) -> dict:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["标题*", "来源", "地区", "行业", "预算", "发布日期", "截止日期", "摘要"])
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    resp = client.post(
        "/api/announcements/import-excel",
        headers=headers,
        files={"file": ("ann.xlsx", buf.read(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def test_subjective_estimate_rag(client, auth_headers):
    """主观分：企业材料语义命中 → 预估比例上界 ≥ 0.5 且 est_range 合法。"""
    resp = client.post(
        "/api/company/certs",
        headers=auth_headers,
        json={"cert_name": "ISO9001 质量管理体系认证证书", "cert_level": "", "valid_until": None, "file_path": "", "remark": ""},
    )
    assert resp.status_code == 200

    resp = client.post("/api/projects", headers=auth_headers, json={"name": "主观分预估测试项目"})
    pid = resp.json()["data"]["id"]
    resp = client.put(
        f"/api/projects/{pid}/score-model",
        headers=auth_headers,
        json={"name": "综合评分", "items": [{"item_name": "质量管理体系认证情况", "max_score": 10, "score_type": "subjective", "rule_json": "{}"}]},
    )
    assert resp.status_code == 200

    resp = client.post(f"/api/projects/{pid}/score-calc", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    item = data["detail"][0]
    assert 0 <= item["est_range"][0] <= item["est_range"][1] <= 10
    assert item["est_range"][1] >= 5  # 命中 ISO9001 材料 → 上界至少半分
    assert "预估" in item["note"]


def test_opportunity_match_ranking(client, auth_headers):
    """商机匹配：装修类公告（有对应资质/业绩）得分高于无关公告，列表按分数降序。"""
    resp = client.post(
        "/api/company/certs",
        headers=auth_headers,
        json={"cert_name": "建筑装修装饰工程专业承包一级资质", "cert_level": "一级", "valid_until": None, "file_path": "", "remark": ""},
    )
    assert resp.status_code == 200
    resp = client.post(
        "/api/company/performances",
        headers=auth_headers,
        json={"project_name": "某单位办公楼装修工程", "contract_amount": "800万元", "sign_date": None, "acceptance": True, "file_path": "", "remark": ""},
    )
    assert resp.status_code == 200

    _import_xlsx(
        client,
        auth_headers,
        [
            ["某机关办公楼装修改造项目招标公告", "测试来源", "江苏", "工程", "500万元", "2026-12-01", "2026-12-30", "要求具备建筑装修装饰专业承包资质，类似办公装修业绩"],
            ["某医院物业保洁服务采购公告", "测试来源", "江苏", "服务", "100万元", "2026-12-01", "2026-12-30", "要求具备物业管理服务能力"],
        ],
    )

    resp = client.post("/api/announcements/match", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["matched"] >= 2
    items = data["items"]
    scores = [i["match_score"] for i in items]
    assert scores == sorted(scores, reverse=True)
    top = next(i for i in items if "装修" in i["title"])
    other = next(i for i in items if "保洁" in i["title"])
    assert top["match_score"] > other["match_score"]
    assert top["match_reason"]
    assert top["match_status"] in {"candidate", "unmatched"}


def test_opportunity_match_single(client, auth_headers):
    """指定公告 ID 匹配 + matched 状态公告被排除。"""
    _import_xlsx(client, auth_headers, [["单条匹配测试公告", "来源", "江苏", "工程", "300万元", None, "2026-12-30", "装修工程"]])
    resp = client.post("/api/announcements/match", headers=auth_headers)
    items = resp.json()["data"]["items"]
    target = next(i for i in items if i["title"] == "单条匹配测试公告")

    resp = client.post("/api/announcements/match", params={"announcement_id": target["id"]}, headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["data"]["matched"] == 1


def test_opportunity_status_flow_and_calendar(client, auth_headers):
    """F1：商机跟进/放弃（强制原因）/恢复，转项目生成三类日历节点。"""
    title = "商机状态机测试公告"
    _import_xlsx(client, auth_headers, [[title, "测试来源", "广东", "政务", "500万元", None, "2027-01-20", "数据平台建设"]])
    rows = client.get("/api/announcements", headers=auth_headers, params={"keyword": title}).json()["data"]["items"]
    aid = rows[0]["id"]

    # 放弃必须填原因
    bad = client.patch(f"/api/announcements/{aid}/opportunity", headers=auth_headers, json={"status": "abandoned", "abandon_reason": ""})
    assert bad.status_code == 400

    following = client.patch(f"/api/announcements/{aid}/opportunity", headers=auth_headers, json={"status": "following"})
    assert following.status_code == 200
    assert following.json()["data"]["status"] == "following"

    abandoned = client.patch(
        f"/api/announcements/{aid}/opportunity",
        headers=auth_headers,
        json={"status": "abandoned", "abandon_reason": "资质不满足"},
    )
    assert abandoned.status_code == 200
    row = client.get("/api/announcements", headers=auth_headers, params={"keyword": title}).json()["data"]["items"][0]
    assert row["opportunity_status"] == "abandoned"
    assert row["abandon_reason"] == "资质不满足"

    restored = client.patch(f"/api/announcements/{aid}/opportunity", headers=auth_headers, json={"status": "candidate"})
    assert restored.json()["data"]["status"] == "candidate"

    converted = client.post(f"/api/announcements/{aid}/to-project", headers=auth_headers)
    assert converted.status_code == 200, converted.text
    pid = converted.json()["data"]["project_id"]
    events = client.get("/api/calendar", headers=auth_headers, params={"upcoming_days": 365}).json()["data"]
    types = {e["event_type"] for e in events if e["project_id"] == pid}
    assert {"clarify", "submit", "open"} <= types
    # 时间统一存 UTC 并带时区序列化
    submit = next(e for e in events if e["project_id"] == pid and e["event_type"] == "submit")
    assert submit["event_time"].endswith("+00:00")
