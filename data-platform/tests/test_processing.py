"""数据加工测试（PRD F17）：文档解析、数据集导出、文件体检。"""
import io
import os
import tempfile

_TMP = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_TMP.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_TMP.name}"
os.environ["APP_ENV"] = "test"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)


@pytest.fixture()
def temp_env(monkeypatch, tmp_path):
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    monkeypatch.setattr(get_settings(), "DATABASE_URL", f"sqlite:///{path}", raising=True)
    monkeypatch.setattr(get_settings(), "STORAGE_DIR", str(tmp_path), raising=True)
    return tmp_path


def _docx_bytes() -> bytes:
    from docx import Document

    doc = Document()
    doc.add_heading("第一章 投标人须知", level=1)
    doc.add_paragraph("投标人须具备电子与智能化工程专业承包二级资质。")
    doc.add_heading("第二章 评标办法", level=1)
    doc.add_paragraph("类似项目业绩每提供一个得 2 分。")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "参数"
    table.cell(0, 1).text = "要求"
    table.cell(1, 0).text = "并发"
    table.cell(1, 1).text = "≥1000"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_process_docx(temp_env):
    resp = client.post(
        "/process/file",
        files={"file": ("招标文件.docx", _docx_bytes(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["quality"]["file_type"] == "docx"
    assert data["quality"]["chunks"] >= 4
    assert data["quality"]["tables"] == 1
    assert data["preview"]


def test_dataset_export_announcement(temp_env):
    from app.crawler.service import AnnouncementRow, _make_session

    db = _make_session()
    try:
        db.add(AnnouncementRow(title="数据集导出测试公告", source="ccgp", region="广东"))
        db.commit()
    finally:
        db.close()

    resp = client.post("/datasets/export", json={"kind": "announcement"})
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["count"] == 1
    assert os.path.exists(data["path"])

    rows = client.get("/datasets").json()["data"]
    assert any(r["name"].startswith("announcement_") for r in rows)


def test_file_health_stats(temp_env):
    from app.crawler.service import AnnouncementRow, _make_session

    fake = temp_env / "bad.pdf"
    fake.write_bytes(b"NOTPDF")
    db = _make_session()
    try:
        db.add(AnnouncementRow(title="损坏文件公告", source="ccgp", file_path=str(fake)))
        db.add(AnnouncementRow(title="丢失文件公告", source="ccgp", file_path=str(temp_env / "missing.pdf")))
        db.commit()
    finally:
        db.close()

    data = client.get("/stats").json()["data"]
    assert data["file_corrupt"] == 1
    assert data["file_missing"] == 1
