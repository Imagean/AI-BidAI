"""数据治理接口测试：临时库造数据，验证 /stats 统计与 /clean/run 清洗。

不修改既有 tests/test_crawler.py；通过 fixture 将共享配置切换到独立临时库，
不影响 crawler 用例（pytest 按文件名顺序先执行 test_crawler.py）。
"""
import os
import tempfile

# 独立运行本文件时的兜底环境（在导入 app 之前设置）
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
def gov_db(monkeypatch):
    """每个用例切换到独立临时库（_make_session 每次调用时读取 settings.DATABASE_URL）。"""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    url = f"sqlite:///{path}"
    monkeypatch.setattr(get_settings(), "DATABASE_URL", url, raising=True)
    return url


def _seed(**kwargs):
    from app.crawler.service import AnnouncementRow, _make_session

    db = _make_session()
    try:
        db.add(AnnouncementRow(**kwargs))
        db.commit()
    finally:
        db.close()


def _seed_governance_fixture_data():
    _seed(title="", source="ccgp", file_path="")                       # 空标题
    _seed(title="重复标题A", source="ccgp", file_path="files/a.pdf")     # 重复（较早，保留）
    _seed(title="重复标题A", source="ggzy", file_path="")               # 重复（较晚，应被删）
    _seed(title="长" * 300, source="ccgp", file_path="")                # 超长标题
    _seed(title="唯一标题B", source="ggzy", file_path="files/b.pdf")


def test_stats_counts_by_source(gov_db):
    _seed_governance_fixture_data()
    resp = client.get("/stats")
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["announcement_total"] == 5
    assert data["announcement_by_source"] == {"ccgp": 3, "ggzy": 2}
    assert data["tender_file_total"] == 2  # 仅两行 file_path 非空


def test_clean_dry_run_only_counts(gov_db):
    _seed_governance_fixture_data()
    resp = client.post("/clean/run", json={"dry_run": True})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["dry_run"] is True
    assert data["scanned"] == 5
    assert data["empty"] == 1
    assert data["truncated"] == 1
    assert data["duplicate_groups"] == 1
    assert data["removed"] == 0

    # dry_run 不落库：数据不变
    resp = client.get("/stats")
    assert resp.json()["data"]["announcement_total"] == 5


def test_clean_run_truncates_and_deletes_duplicates(gov_db):
    _seed_governance_fixture_data()
    resp = client.post("/clean/run", json={"dry_run": False})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["dry_run"] is False
    assert data["scanned"] == 5
    assert data["empty"] == 1
    assert data["truncated"] == 1
    assert data["duplicate_groups"] == 1
    assert data["removed"] == 1

    from app.crawler.service import AnnouncementRow, _make_session

    db = _make_session()
    try:
        remaining = db.query(AnnouncementRow).all()
        assert len(remaining) == 4
        # 重复标题只保留最早一条（ccgp 来源）
        dup_rows = [r for r in remaining if r.title == "重复标题A"]
        assert len(dup_rows) == 1
        assert dup_rows[0].source == "ccgp"
        # 超长标题被截断为 250 字符并带标记（幂等：不再超长）
        long_rows = [r for r in remaining if r.title.endswith("[已截断]")]
        assert len(long_rows) == 1
        assert len(long_rows[0].title) == 250
    finally:
        db.close()

    # 二次清洗：无新增可清项
    resp = client.post("/clean/run", json={"dry_run": True})
    data = resp.json()["data"]
    assert data["truncated"] == 0
    assert data["duplicate_groups"] == 0


def test_clean_empty_table(gov_db):
    resp = client.post("/clean/run", json={"dry_run": False})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["scanned"] == 0
    assert data["removed"] == 0
