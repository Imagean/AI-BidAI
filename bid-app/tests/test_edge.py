"""边角项测试：文件原文接口 / Agent 运行指标 / 中标率看板 / 报告证据定位字段。"""
import io

import pytest


@pytest.fixture(scope="module")
def auth_headers(client):
    from tests.conftest import admin_login

    return admin_login(client)


def _make_pdf(lines: list[str]) -> bytes:
    try:
        import pymupdf as fitz
    except ImportError:  # noqa: F401
        import fitz

    doc = fitz.open()
    page = doc.new_page()
    rect = fitz.Rect(40, 40, 555, 800)
    page.insert_textbox(rect, "\n".join(lines), fontname="china-s", fontsize=11)
    buf = io.BytesIO()
    doc.save(buf)
    doc.close()
    return buf.getvalue()


@pytest.fixture(scope="module")
def project_file(client, auth_headers):
    resp = client.post("/api/projects", headers=auth_headers, json={"name": "边角项测试项目"})
    pid = resp.json()["data"]["id"]
    pdf = _make_pdf(["第一章 投标人须知", "★投标人须具备一级资质", "近三年类似业绩不少于3个"])
    resp = client.post(
        f"/api/projects/{pid}/files",
        headers=auth_headers,
        files={"file": ("edge.pdf", pdf, "application/pdf")},
    )
    fid = resp.json()["data"]["id"]
    assert client.post(f"/api/files/{fid}/parse", headers=auth_headers).status_code == 200
    assert client.post(f"/api/files/{fid}/extract", headers=auth_headers).status_code == 200
    return {"pid": pid, "fid": fid}


def test_file_raw_download(client, auth_headers, project_file):
    resp = client.get(f"/api/files/{project_file['fid']}/raw", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/pdf")
    assert resp.content[:4] == b"%PDF"
    assert "attachment" in resp.headers.get("content-disposition", "")

    # 未认证 / 不存在
    assert client.get(f"/api/files/{project_file['fid']}/raw").status_code == 401
    assert client.get("/api/files/999999/raw", headers=auth_headers).status_code == 404


def test_file_raw_missing_on_disk(client, auth_headers, project_file):
    """数据库有记录但磁盘文件丢失 → 404（前端 PDF 预览给出明确提示）。"""
    from pathlib import Path

    from app.db.session import SessionLocal
    from app.models.tender import TenderFile

    db = SessionLocal()
    try:
        tf = db.get(TenderFile, project_file["fid"])
        path = Path(tf.file_path)
        content = path.read_bytes()
    finally:
        db.close()

    path.unlink()
    try:
        resp = client.get(f"/api/files/{project_file['fid']}/raw", headers=auth_headers)
        assert resp.status_code == 404
        assert "丢失" in resp.json()["detail"]
    finally:
        path.write_bytes(content)


def test_check_report_has_citation_locator(client, auth_headers, project_file):
    """报告条目带 file_id/source_page，供前端 PDF 定位。"""
    assert client.post(f"/api/projects/{project_file['pid']}/check/run", headers=auth_headers).status_code == 200
    report = client.get(f"/api/projects/{project_file['pid']}/check/report", headers=auth_headers).json()["data"]
    assert report["items"]
    for item in report["items"]:
        assert "file_id" in item and "source_page" in item
        assert item["source_page"] is not None and item["source_page"] >= 1
    assert any(i["file_id"] == project_file["fid"] for i in report["items"])


def test_agent_stats(client, auth_headers, project_file):
    """Agent 指标：先产生工具调用，再校验成功率/任务完成率聚合。"""
    client.post("/api/agent/chat", headers=auth_headers, json={"message": "这个项目我们能不能投？"})
    client.post("/api/agent/chat", headers=auth_headers, json={"message": "招标人 华建集团 信用如何？"})
    client.post(f"/api/projects/{project_file['pid']}/tasks/generate", headers=auth_headers)

    resp = client.get("/api/agent/stats", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["total_calls"] >= 3
    assert 0 <= data["success_rate"] <= 1
    tools = {t["tool"] for t in data["by_tool"]}
    assert "mysql.latest_check_summary" in tools and "mock-credit-api.query_company_credit" in tools
    assert data["tasks"]["total"] >= 1
    assert 0 <= data["tasks"]["completion_rate"] <= 1


def test_agent_stats_counts_failed_tool(client, auth_headers):
    """工具执行失败也计入调用次数，成功率随之下降（审计口径）。"""
    from app.db.session import SessionLocal
    from app.mcp import TOOL_REGISTRY, call_tool

    ready = client.get("/api/agent/stats", headers=auth_headers).json()["data"]
    before_total = ready["total_calls"]

    def boom(db=None, **kwargs):
        raise RuntimeError("模拟工具异常")

    original = TOOL_REGISTRY["mysql.project_stats"]
    TOOL_REGISTRY["mysql.project_stats"] = boom
    db = SessionLocal()
    try:
        trace = call_tool(db, 1, "mysql.project_stats", {})
    finally:
        TOOL_REGISTRY["mysql.project_stats"] = original
        db.close()

    assert trace["ok"] is False
    after = client.get("/api/agent/stats", headers=auth_headers).json()["data"]
    assert after["total_calls"] == before_total + 1
    assert after["success_rate"] < 1
    tool = next(t for t in after["by_tool"] if t["tool"] == "mysql.project_stats")
    assert tool["calls"] >= 1 and tool["success_rate"] < 1


def test_competitors_winrate(client, auth_headers):
    resp = client.post(
        "/api/awards/import",
        headers=auth_headers,
        json=[
            {"project_name": "办公楼装修A", "winner_name": "华建集团", "amount": "320万元", "region": "江苏", "industry": "工程"},
            {"project_name": "办公楼装修B", "winner_name": "华建集团", "amount": "800万元", "region": "江苏", "industry": "工程"},
            {"project_name": "保洁服务C", "winner_name": "洁美物业", "amount": "80万元", "region": "江苏", "industry": "服务"},
            {"project_name": "信息化D", "winner_name": "智数科技", "amount": "1200万元", "region": "浙江", "industry": "信息化"},
        ],
    )
    assert resp.status_code == 200

    data = client.get("/api/competitors/winrate", headers=auth_headers).json()["data"]
    assert data["total_records"] >= 4
    industries = {i["industry"]: i for i in data["by_industry"]}
    assert industries["工程"]["count"] == 2 and industries["工程"]["winner_count"] == 1
    bands = {b["band"]: b for b in data["by_amount_band"]}
    assert bands["100万以下"]["count"] >= 1
    assert bands["1000万以上"]["count"] >= 1
    hua = next(w for w in data["top_winners"] if w["winner"] == "华建集团")
    assert hua["count"] == 2
    assert 0 < hua["share"] <= 1
    # 列表按次数降序
    counts = [w["count"] for w in data["top_winners"]]
    assert counts == sorted(counts, reverse=True)
    # 行业份额之和≈1（逐项四位小数四舍五入，允许微小误差）
    assert abs(sum(i["share"] for i in data["by_industry"]) - 1.0) < 5e-3


def test_competitors_winrate_unknown_amount_and_bands(client, auth_headers):
    """金额无法解析计入 unknown_amount；区间边界 100/500/1000 万归属正确。"""
    resp = client.post(
        "/api/awards/import",
        headers=auth_headers,
        json=[
            {"project_name": "面议项目", "winner_name": "边界测试A", "amount": "面议", "industry": "边界行业"},
            {"project_name": "边界99", "winner_name": "边界测试B", "amount": "99万", "industry": "边界行业"},
            {"project_name": "边界100", "winner_name": "边界测试C", "amount": "100万元", "industry": "边界行业"},
            {"project_name": "边界500", "winner_name": "边界测试D", "amount": "500万元", "industry": "边界行业"},
            {"project_name": "边界1000", "winner_name": "边界测试E", "amount": "1000万元", "industry": "边界行业"},
        ],
    )
    assert resp.status_code == 200

    data = client.get("/api/competitors/winrate", headers=auth_headers).json()["data"]
    assert data["unknown_amount"] >= 1
    bands = {b["band"]: b for b in data["by_amount_band"]}
    assert bands["100万以下"]["count"] >= 1  # 99 万
    assert bands["100-500万"]["count"] >= 1  # 100 万
    assert bands["500-1000万"]["count"] >= 1  # 500 万
    assert bands["1000万以上"]["count"] >= 1  # 1000 万
    # 各区间记录数合计 + unknown（未计入区间）= 总记录数
    assert sum(b["count"] for b in data["by_amount_band"]) + data["unknown_amount"] == data["total_records"]
