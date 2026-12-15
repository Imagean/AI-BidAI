import os

# 测试使用内存 SQLite（StaticPool 共享连接），避免文件锁与残留数据
os.environ["DATABASE_URL"] = "sqlite://"
os.environ["APP_ENV"] = "test"
# 测试一律关闭真实 LLM 调用（LLM 路径由 monkeypatch 单测覆盖），避免慢速与不确定性
os.environ["LLM_API_KEY"] = ""
# Chroma 用内存模式 + HashEmbedding，保证测试确定性且不下载模型
os.environ["CHROMA_PATH"] = ":ephemeral:"
os.environ["EMBEDDING_MODEL"] = ""
# 测试不触发真实 OCR 模型加载
os.environ["TENDER_OCR_ENABLED"] = "0"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


def admin_login(client) -> dict:
    resp = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    assert resp.status_code == 200
    token = resp.json()["data"]["access_token"]
    return {"Authorization": f"Bearer {token}"}
