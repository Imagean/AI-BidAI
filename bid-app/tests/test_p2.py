"""P2 缺口测试：要求冲突检测 / n8n 集成 / 证书 OCR。"""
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


# ---------- P2-1 要求冲突检测 ----------
def test_conflict_detect_and_list(client, auth_headers):
    resp = client.post("/api/projects", headers=auth_headers, json={"name": "冲突检测项目"})
    pid = resp.json()["data"]["id"]

    pdf = _make_pdf(
        [
            "第一章 投标人须知",
            "第一章 投标人须知前附表",
            "★投标人须具备一级资质",
            "工期不超过30天",
            "工期不超过45天",
            "质保期不少于1年",
            "质保期不少于2年",
        ]
    )
    resp = client.post(f"/api/projects/{pid}/files", headers=auth_headers, files={"file": ("c.pdf", pdf, "application/pdf")})
    fid = resp.json()["data"]["id"]
    assert client.post(f"/api/files/{fid}/parse", headers=auth_headers).status_code == 200
    assert client.post(f"/api/files/{fid}/extract", headers=auth_headers).status_code == 200

    resp = client.post(f"/api/projects/{pid}/conflicts/detect", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    topics = {c["topic"] for c in data["conflicts"]}
    assert "工期" in topics and "质保期" in topics
    assert data["count"] >= 2
    gw = next(c for c in data["conflicts"] if c["topic"] == "工期")
    assert len({v["value"] for v in gw["values"]}) == 2
    assert "澄清" in gw["question"] or "明确" in gw["question"]

    # 落库可查
    resp = client.get(f"/api/projects/{pid}/conflicts", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["data"]["count"] >= 2

    # 无要求项目 → 400
    resp = client.post("/api/projects", headers=auth_headers, json={"name": "无要求冲突项目"})
    pid2 = resp.json()["data"]["id"]
    assert client.post(f"/api/projects/{pid2}/conflicts/detect", headers=auth_headers).status_code == 400
    # 项目不存在 → 404
    assert client.post("/api/projects/999999/conflicts/detect", headers=auth_headers).status_code == 404


def test_conflict_rule_unit():
    from app.api.conflict import detect_conflicts_rule

    reqs = [
        type("R", (), dict(id=1, item_no="R001", content="工期不超过30天", source_page=1))(),
        type("R", (), dict(id=2, item_no="R002", content="工期不超过45天", source_page=2))(),
        type("R", (), dict(id=3, item_no="R003", content="投标保证金不超过80万元", source_page=3))(),
        type("R", (), dict(id=4, item_no="R004", content="投标保证金不超过80万元", source_page=4))(),
        # 仅一个捕获组的主题（预付款比例/业绩数量）曾触发 m.group(2) IndexError
        type("R", (), dict(id=5, item_no="R005", content="预付款比例30%", source_page=5))(),
        type("R", (), dict(id=6, item_no="R006", content="预付款比例20%", source_page=6))(),
        type("R", (), dict(id=7, item_no="R007", content="业绩不少于3个", source_page=7))(),
        type("R", (), dict(id=8, item_no="R008", content="业绩不少于5个", source_page=8))(),
    ]
    conflicts = detect_conflicts_rule(reqs)
    topics = {c["topic"] for c in conflicts}
    assert "工期" in topics and "预付款比例" in topics and "业绩数量" in topics
    gw = next(c for c in conflicts if c["topic"] == "工期")
    assert {v["value"] for v in gw["values"]} == {"30天", "45天"}


# ---------- P2-2 n8n 集成 ----------
def test_n8n_not_configured(client, auth_headers):
    resp = client.get("/api/integrations/n8n", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["data"]["configured"] is False

    resp = client.post("/api/integrations/n8n/test", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["data"]["sent"] is False

    resp = client.post("/api/integrations/n8n/weekly-report", headers=auth_headers)
    assert resp.status_code == 200
    report = resp.json()["data"]["report"]
    assert "period" in report and "check_verdicts" in report and isinstance(report["upcoming_deadlines"], list)


def test_n8n_push_with_webhook(client, auth_headers, monkeypatch):
    """配置 webhook + mock httpx → 推送成功并落日志。"""
    import app.integrations.n8n as n8n

    class FakeResp:
        status_code = 200
        text = '{"ok":true}'

    monkeypatch.setattr(n8n.settings, "N8N_WEBHOOK_URL", "http://n8n.local/webhook/bidai")
    monkeypatch.setattr(n8n.httpx, "post", lambda url, **kw: FakeResp())

    resp = client.post("/api/integrations/n8n/test", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["sent"] is True and data["success"] is True and data["status_code"] == 200

    status = client.get("/api/integrations/n8n", headers=auth_headers).json()["data"]
    assert status["configured"] is True
    assert any(log["event"] == "test" and log["success"] for log in status["recent_logs"])


# ---------- P2-3 证书 OCR ----------
def test_parse_cert_fields_unit():
    from app.ocr.cert_ocr import parse_cert_fields

    text = "\n".join(
        [
            "建筑业企业资质证书",
            "资质类别及等级：建筑装修装饰工程专业承包一级",
            "证书编号：D234567890",
            "有效期至：2027年12月31日",
        ]
    )
    fields = parse_cert_fields(text)
    assert "资质证书" in fields["cert_name"]
    assert fields["cert_level"] == "一级"
    assert fields["valid_until"] == "2027-12-31"
    assert fields["serial_no"] == "D234567890"


def test_ocr_endpoint(client, auth_headers, monkeypatch):
    import app.ocr.cert_ocr as ocr_mod

    monkeypatch.setattr(
        ocr_mod,
        "ocr_image",
        lambda path: "资质证书\n建筑装修装饰工程专业承包二级\n证书编号：D111\n有效期至：2028/06/30",
    )
    resp = client.post(
        "/api/company/certs/ocr",
        headers=auth_headers,
        files={"file": ("cert.png", b"\x89PNG fake", "image/png")},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["cert_level"] == "二级"
    assert data["valid_until"] == "2028-06-30"
    assert data["serial_no"] == "D111"

    # 非法格式
    resp = client.post("/api/company/certs/ocr", headers=auth_headers, files={"file": ("cert.pdf", b"%PDF", "application/pdf")})
    assert resp.status_code == 400


def test_ocr_unavailable_returns_503(client, auth_headers, monkeypatch):
    import app.ocr.cert_ocr as ocr_mod

    def boom(path):
        raise ocr_mod.OcrUnavailable("OCR 引擎不可用：模拟")

    monkeypatch.setattr(ocr_mod, "ocr_image", boom)
    resp = client.post(
        "/api/company/certs/ocr",
        headers=auth_headers,
        files={"file": ("cert.jpg", b"fake", "image/jpeg")},
    )
    assert resp.status_code == 503
    assert "手工录入" in resp.json()["detail"]
