"""招标文件解析测试（PRD F3）：PDF/DOCX 支持与解析质量报告。"""
import io
import json


def _headers(client):
    from tests.conftest import admin_login

    return admin_login(client)


def _docx_bytes() -> bytes:
    from docx import Document

    doc = Document()
    doc.add_heading("第一章 投标人须知", level=1)
    doc.add_paragraph("投标人须具备电子与智能化工程专业承包二级资质，并提供证书复印件。")
    doc.add_paragraph("投标文件须加盖投标人公章，正本一份、副本四份。")
    doc.add_heading("第二章 评标办法", level=1)
    doc.add_paragraph("类似项目业绩每提供一个得 2 分，最高得 6 分。")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "技术参数"
    table.cell(0, 1).text = "要求"
    table.cell(1, 0).text = "并发用户数"
    table.cell(1, 1).text = "不低于 1000"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_docx_upload_parse_and_quality(client):
    headers = _headers(client)
    project_id = client.post("/api/projects", headers=headers, json={"name": "DOCX解析测试项目"}).json()["data"]["id"]

    resp = client.post(
        f"/api/projects/{project_id}/files",
        headers=headers,
        files={"file": ("招标文件.docx", _docx_bytes(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
    assert resp.status_code == 200, resp.text
    file_id = resp.json()["data"]["id"]

    resp = client.post(f"/api/files/{file_id}/parse", headers=headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["chunks"] >= 4
    quality = data["quality"]
    assert quality["file_type"] == "docx"
    assert quality["tables"] >= 1
    assert quality["chars"] > 20

    resp = client.get(f"/api/files/{file_id}/quality", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["data"]["quality"]["file_type"] == "docx"

    chunks = client.get(f"/api/files/{file_id}/chunks", headers=headers).json()["data"]
    assert any("电子与智能化" in c["content"] for c in chunks)


def test_reject_unsupported_file_type(client):
    headers = _headers(client)
    project_id = client.post("/api/projects", headers=headers, json={"name": "非法格式测试项目"}).json()["data"]["id"]
    resp = client.post(
        f"/api/projects/{project_id}/files",
        headers=headers,
        files={"file": ("招标文件.txt", b"hello", "text/plain")},
    )
    assert resp.status_code == 400


def test_extract_score_model_from_tender(client, monkeypatch):
    headers = _headers(client)
    project_id = client.post("/api/projects", headers=headers, json={"name": "评分抽取测试项目"}).json()["data"]["id"]
    file_id = client.post(
        f"/api/projects/{project_id}/files",
        headers=headers,
        files={"file": ("评分文件.docx", _docx_bytes(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    ).json()["data"]["id"]
    assert client.post(f"/api/files/{file_id}/parse", headers=headers).status_code == 200

    from app.core import llm as llm_core
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "LLM_API_KEY", "test-key")
    monkeypatch.setattr(
        llm_core,
        "llm_chat",
        lambda prompt, timeout=60.0, scene="default": json.dumps(
            {
                "model_name": "综合评分法",
                "items": [
                    {
                        "item_name": "类似项目业绩",
                        "max_score": 6,
                        "score_type": "objective",
                        "rule_json": json.dumps({"metric": "performance_count", "threshold": 3}),
                        "score_type_extra": "每提供一个得2分",
                    },
                    {
                        "item_name": "技术方案",
                        "max_score": 20,
                        "score_type": "subjective",
                        "rule_json": "{}",
                        "score_type_extra": "方案完整性、可行性",
                    },
                ],
            },
            ensure_ascii=False,
        ),
    )

    resp = client.post(f"/api/projects/{project_id}/score-model/extract", headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["items"] == 2

    resp = client.post(f"/api/projects/{project_id}/score-calc", headers=headers)
    assert resp.status_code == 200, resp.text
    assert len(resp.json()["data"]["detail"]) == 2
