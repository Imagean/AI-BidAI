"""model-gateway 测试：stub 模式下的 /llm/chat、/embeddings、/calls/stats 与日志写入。"""
import math
import os
import tempfile

# 必须在导入 app 之前设置环境（stub 模式 + 临时库）
_TMP = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_TMP.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_TMP.name}"
os.environ["LLM_API_KEY"] = ""
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from app.db import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.models import ModelCallLog  # noqa: E402

client = TestClient(app)


def test_health():
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_chat_stub_and_log_written():
    resp = client.post(
        "/llm/chat",
        json={
            "messages": [{"role": "user", "content": "请帮我分析这份招标文件的关键条款"}],
            "temperature": 0.5,
            "scene": "extract_test",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0
    data = body["data"]
    question = "请帮我分析这份招标文件的关键条款"
    assert data["content"] == (
        f"【模型未配置】收到{len(question)}字提问，请配置LLM_API_KEY后接入真实模型。要点复述：{question}"
    )
    assert data["stub"] is True

    # 日志落库
    with SessionLocal() as db:
        logs = db.query(ModelCallLog).filter(ModelCallLog.scene == "extract_test").all()
        assert len(logs) == 1
        log = logs[0]
        assert log.ok is True
        assert log.error is None
        assert log.prompt_chars == len(question)
        assert log.completion_chars == len(data["content"])


def test_chat_stub_truncates_recap_to_50_chars():
    long_question = "长" * 80
    resp = client.post("/llm/chat", json={"messages": [{"role": "user", "content": long_question}], "scene": "s"})
    data = resp.json()["data"]
    assert f"收到80字提问" in data["content"]
    assert f"要点复述：{'长' * 50}" in data["content"]


def test_chat_api_failure_falls_back_to_stub(monkeypatch):
    from app.core.config import get_settings
    from app.main import settings as app_settings

    monkeypatch.setattr(app_settings, "LLM_API_KEY", "fake-key", raising=True)

    def boom(*args, **kwargs):
        raise RuntimeError("api down")

    monkeypatch.setattr("app.main.httpx.post", boom)
    resp = client.post(
        "/llm/chat",
        json={"messages": [{"role": "user", "content": "回退测试"}], "scene": "fallback_test"},
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["stub"] is True
    assert "【模型未配置】" in data["content"]

    with SessionLocal() as db:
        log = db.query(ModelCallLog).filter(ModelCallLog.scene == "fallback_test").one()
        assert log.ok is False
        assert "api down" in (log.error or "")


def test_embeddings_stub_deterministic_normalized():
    texts = ["保证金条款", "工期要求条款"]
    resp = client.post("/embeddings", json={"texts": texts})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["stub"] is True
    assert data["dim"] == 16
    vectors = data["embeddings"]
    assert len(vectors) == 2 and all(len(v) == 16 for v in vectors)
    for vec in vectors:
        assert math.isclose(sum(x * x for x in vec), 1.0, abs_tol=1e-5)
    # 确定性：相同文本两次结果一致；不同文本向量不同
    resp2 = client.post("/embeddings", json={"texts": [texts[0], texts[1]]})
    assert resp2.json()["data"]["embeddings"] == vectors
    assert vectors[0] != vectors[1]


def test_chat_provider_override():
    """请求级 provider 覆盖：草稿对比时指定 api/local，不影响场景路由配置。"""
    resp = client.post(
        "/llm/chat",
        json={"messages": [{"role": "user", "content": "对比测试"}], "scene": "draft", "provider": "api"},
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["route"]["provider"] == "api"
    assert data["stub"] is True


def test_calls_stats_aggregation():
    # 前置测试已写入 extract_test(成功) 与 fallback_test(失败) 各一条
    resp = client.get("/calls/stats")
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0
    groups = {g["scene"]: g for g in body["data"]["groups"]}
    assert groups["extract_test"]["calls"] == 1
    assert groups["extract_test"]["success_rate"] == 1.0
    assert groups["fallback_test"]["calls"] == 1
    assert groups["fallback_test"]["success_rate"] == 0.0
    assert body["data"]["total"] >= 2
    assert groups["extract_test"]["avg_latency_ms"] >= 0


def test_calls_stats_token_and_cost():
    """成本报表：token 估算（字符/2）与按单价折算成本。"""
    resp = client.get("/calls/stats")
    data = resp.json()["data"]
    assert "total_tokens" in data and "total_cost" in data
    assert data["price"]["input_per_1k"] > 0 and data["price"]["output_per_1k"] > 0
    g = next(x for x in data["groups"] if x["scene"] == "extract_test")
    assert g["prompt_tokens"] == g["prompt_tokens"] >= 0
    assert g["total_tokens"] == g["prompt_tokens"] + g["completion_tokens"]
    expected = (
        g["prompt_tokens"] / 1000 * data["price"]["input_per_1k"]
        + g["completion_tokens"] / 1000 * data["price"]["output_per_1k"]
    )
    assert abs(g["estimated_cost"] - round(expected, 4)) < 1e-4
    assert data["total_cost"] >= g["estimated_cost"]


# ---------- 成本报表：单元测试（纯函数） ----------
def test_estimate_cost_unit_zero_and_formula():
    from app.main import _estimate_cost, settings

    assert _estimate_cost(0, 0) == {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "estimated_cost": 0.0,
    }
    # 2000 字符输入 → 1000 token；1000 字符输出 → 500 token
    usage = _estimate_cost(2000, 1000)
    assert usage["prompt_tokens"] == 1000
    assert usage["completion_tokens"] == 500
    assert usage["total_tokens"] == 1500
    expected = (
        1000 / 1000 * settings.LLM_PRICE_INPUT_PER_1K
        + 500 / 1000 * settings.LLM_PRICE_OUTPUT_PER_1K
    )
    assert usage["estimated_cost"] == round(expected, 4)


def test_estimate_cost_unit_odd_chars_floor_and_prices(monkeypatch):
    from app.main import _estimate_cost, settings

    # 奇数长度向下取整
    usage = _estimate_cost(3, 3)
    assert usage["prompt_tokens"] == 1 and usage["completion_tokens"] == 1

    # 单价可配置：输入 1 元/千、输出 2 元/千
    monkeypatch.setattr(settings, "LLM_PRICE_INPUT_PER_1K", 1.0, raising=True)
    monkeypatch.setattr(settings, "LLM_PRICE_OUTPUT_PER_1K", 2.0, raising=True)
    usage = _estimate_cost(2000, 2000)  # 1000 in + 1000 out
    assert usage["estimated_cost"] == 3.0


# ---------- 成本报表：集成测试（多场景聚合） ----------
def test_calls_stats_multi_scene_aggregation():
    """同一场景多次调用 → 聚合 calls/tokens/cost；分组成本合计等于 total_cost。"""
    from app.db import SessionLocal
    from app.models import ModelCallLog

    with SessionLocal() as db:
        before = (
            db.query(ModelCallLog)
            .filter(ModelCallLog.scene == "cost_agg")
            .count()
        )

    for text in ("成本聚合测试一", "成本聚合测试二"):
        resp = client.post("/llm/chat", json={"messages": [{"role": "user", "content": text}], "scene": "cost_agg"})
        assert resp.status_code == 200

    data = client.get("/calls/stats").json()["data"]
    group = next(g for g in data["groups"] if g["scene"] == "cost_agg")
    assert group["calls"] == before + 2
    assert group["prompt_tokens"] > 0 and group["completion_tokens"] > 0
    assert group["total_tokens"] == group["prompt_tokens"] + group["completion_tokens"]
    assert group["estimated_cost"] > 0

    # total_tokens / total_cost 为各分组之和
    assert data["total_tokens"] == sum(g["total_tokens"] for g in data["groups"])
    assert abs(data["total_cost"] - round(sum(g["estimated_cost"] for g in data["groups"]), 4)) < 1e-6


# ---------- F19 模型路由 ----------
def test_routes_default_config():
    resp = client.get("/routes")
    assert resp.status_code == 200
    data = resp.json()["data"]
    scenes = {item["scene"]: item for item in data["items"]}
    assert {"default", "extract", "judge", "score", "draft", "embedding"} <= set(scenes)
    assert scenes["draft"]["provider"] == "api"
    assert scenes["draft"]["is_custom"] is False
    assert data["providers"]["api"]["model"]
    assert data["providers"]["local"]["model"]


def test_route_put_inherit_and_reset():
    # 场景自定义优先
    resp = client.put("/routes/draft", json={"provider": "local", "model": "qwen-bidstyle-v4", "remark": "文风模型"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["provider"] == "local"
    assert resp.json()["data"]["model"] == "qwen-bidstyle-v4"

    scenes = {item["scene"]: item for item in client.get("/routes").json()["data"]["items"]}
    assert scenes["draft"]["is_custom"] is True
    assert scenes["draft"]["model"] == "qwen-bidstyle-v4"

    # default 路由被未配置场景继承
    client.put("/routes/default", json={"provider": "local", "model": "", "remark": "统一走本地"})
    scenes = {item["scene"]: item for item in client.get("/routes").json()["data"]["items"]}
    assert scenes["judge"]["provider"] == "local"
    assert scenes["judge"]["is_custom"] is False

    # 恢复默认
    client.delete("/routes/default")
    client.delete("/routes/draft")
    scenes = {item["scene"]: item for item in client.get("/routes").json()["data"]["items"]}
    assert scenes["draft"]["provider"] == "api"
    assert scenes["draft"]["is_custom"] is False


class _FakeResponse:
    def __init__(self, payload: dict):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def test_chat_uses_scene_local_route(monkeypatch):
    from app.core.config import get_settings

    settings = get_settings()
    calls = []

    def fake_post(url, json=None, headers=None, timeout=None):
        calls.append({"url": url, "json": json, "headers": headers})
        return _FakeResponse(
            {"choices": [{"message": {"content": "本地微调模型应答"}}], "model": json["model"], "usage": {"prompt_tokens": 3}}
        )

    monkeypatch.setattr("app.main.httpx.post", fake_post)
    client.put("/routes/draft", json={"provider": "local", "model": "qwen-bidstyle-v4", "remark": "test"})
    resp = client.post(
        "/llm/chat",
        json={"messages": [{"role": "user", "content": "生成应答"}], "scene": "draft"},
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["stub"] is False
    assert data["content"] == "本地微调模型应答"
    assert data["route"]["provider"] == "local"
    assert calls[-1]["url"].startswith(settings.LOCAL_LLM_BASE_URL)
    assert calls[-1]["json"]["model"] == "qwen-bidstyle-v4"
    client.delete("/routes/draft")


def test_local_route_falls_back_to_api(monkeypatch):
    from app.main import settings as app_settings

    monkeypatch.setattr(app_settings, "LLM_API_KEY", "fake-key", raising=True)
    calls = []

    def fake_post(url, json=None, headers=None, timeout=None):
        calls.append(url)
        if "127.0.0.1" in url:
            raise RuntimeError("local down")
        return _FakeResponse({"choices": [{"message": {"content": "云端兜底应答"}}], "model": json["model"], "usage": {}})

    monkeypatch.setattr("app.main.httpx.post", fake_post)
    client.put("/routes/qa", json={"provider": "local", "model": "local-model", "remark": "fallback"})
    resp = client.post("/llm/chat", json={"messages": [{"role": "user", "content": "问答"}], "scene": "qa"})
    data = resp.json()["data"]
    assert data["route"]["fallback"] is True
    assert data["content"] == "云端兜底应答"
    assert len(calls) == 2
    client.delete("/routes/qa")

def test_api_key_guard(monkeypatch):
    """配置 GATEWAY_API_KEY 后业务接口需 X-API-Key，健康检查免鉴权。"""
    from app import main as main_mod

    monkeypatch.setattr(main_mod.settings, "GATEWAY_API_KEY", "secret-key")
    assert client.get("/health").status_code == 200
    assert client.get("/calls/stats").status_code == 401
    assert client.get("/calls/stats", headers={"X-API-Key": "secret-key"}).status_code == 200
