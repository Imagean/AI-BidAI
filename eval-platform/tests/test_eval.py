"""eval-platform 测试：三类评测的计算正确性（用已知答案验证指标数值）。"""
import os
import tempfile

# 必须在导入 app 之前设置环境（临时库）
_TMP = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_TMP.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_TMP.name}"
os.environ["APP_ENV"] = "test"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

client = TestClient(app)


@pytest.fixture(scope="module")
def extract_dataset_id() -> int:
    items = [
        {"item_no": 1, "content": "履约保证金为合同总价的10%", "clause_nature": "义务", "category": "保证金"},
        {"item_no": 2, "content": "工期不得超过180日历天", "clause_nature": "要求", "category": "工期"},
    ]
    resp = client.post(
        "/datasets",
        json={"name": "条款抽取评测集", "metric_type": "extract", "items": items},
    )
    assert resp.status_code == 200
    return resp.json()["data"]["id"]


def test_health():
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_dataset_crud(extract_dataset_id):
    resp = client.get("/datasets")
    assert resp.status_code == 200
    rows = {d["id"]: d for d in resp.json()["data"]}
    assert extract_dataset_id in rows
    row = rows[extract_dataset_id]
    assert row["metric_type"] == "extract"
    assert row["item_count"] == 2

    # 非法 metric_type 被拒绝
    bad = client.post("/datasets", json={"name": "x", "metric_type": "unknown", "items": []})
    assert bad.status_code == 422


def test_extract_metrics_known_answer(extract_dataset_id):
    predicted = [
        {  # 命中：标准内容是预测内容的子串，条款性质一致
            "item_no": 1,
            "content": "本项目履约保证金为合同总价的10%，以银行保函形式提交",
            "clause_nature": "义务",
            "category": "保证金",
        },
        {  # 未命中：内容无关
            "item_no": 2,
            "content": "与标准答案完全无关的预测内容",
            "clause_nature": "义务",
            "category": "工期",
        },
        {  # 多余预测（item_no 不在标准答案中）：拉低 precision
            "item_no": 99,
            "content": "多余预测",
            "clause_nature": "义务",
            "category": "其他",
        },
    ]
    resp = client.post(
        "/eval/extract/run",
        json={"dataset_id": extract_dataset_id, "predicted": predicted, "match_mode": "content_contains"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0
    metrics = body["data"]["metrics"]
    # matched=1, precision=1/3, recall=1/2, f1=0.4, 命中项条款性质一致 → 准确率1.0
    assert metrics["matched"] == 1
    assert metrics["total_expected"] == 2
    assert metrics["total_predicted"] == 3
    assert metrics["precision"] == pytest.approx(1 / 3, abs=1e-4)
    assert metrics["recall"] == pytest.approx(0.5, abs=1e-4)
    assert metrics["f1"] == pytest.approx(0.4, abs=1e-4)
    assert metrics["clause_nature_accuracy"] == pytest.approx(1.0, abs=1e-4)


def test_extract_run_requires_existing_dataset():
    resp = client.post("/eval/extract/run", json={"dataset_id": 99999, "predicted": []})
    assert resp.status_code == 404


def test_judge_agreement_rate():
    records = [
        {"expected_verdict": "有效", "actual_verdict": "有效"},
        {"expected_verdict": "无效", "actual_verdict": "无效"},
        {"expected_verdict": "有效", "actual_verdict": "无效"},
    ]
    resp = client.post("/eval/judge/run", json={"records": records})
    assert resp.status_code == 200
    metrics = resp.json()["data"]["metrics"]
    assert metrics["total"] == 3
    assert metrics["agreed"] == 2
    assert metrics["agreement_rate"] == pytest.approx(2 / 3, abs=1e-4)


def test_agent_metrics_known_answer():
    records = [
        {  # 工具全部命中 + 完成
            "task": "检索招标公告",
            "tools_expected": ["web_search", "parse_doc"],
            "tools_used": ["web_search", "parse_doc"],
            "completed": True,
        },
        {  # 多调了一个工具 + 未完成
            "task": "解析条款",
            "tools_expected": ["web_search"],
            "tools_used": ["web_search", "calculator"],
            "completed": False,
        },
        {  # 无工具需求 + 完成
            "task": "总结",
            "tools_expected": [],
            "tools_used": [],
            "completed": True,
        },
    ]
    resp = client.post("/eval/agent/run", json={"records": records})
    assert resp.status_code == 200
    metrics = resp.json()["data"]["metrics"]
    # 交集=3, 调用=4, 期望=3, 完成=2/3
    assert metrics["tool_call_success_rate"] == pytest.approx(3 / 4, abs=1e-4)
    assert metrics["tool_coverage_rate"] == pytest.approx(1.0, abs=1e-4)
    assert metrics["task_completion_rate"] == pytest.approx(2 / 3, abs=1e-4)


def test_runs_history(extract_dataset_id):
    resp = client.get("/eval/runs")
    assert resp.status_code == 200
    all_runs = resp.json()["data"]
    assert len(all_runs) >= 3
    assert all(r["metrics"].get("metric_type") in ("extract", "judge", "agent") for r in all_runs)

    resp = client.get("/eval/runs", params={"dataset_id": extract_dataset_id})
    rows = resp.json()["data"]
    assert len(rows) == 1
    assert rows[0]["dataset_id"] == extract_dataset_id
    assert rows[0]["metrics"]["metric_type"] == "extract"


def test_list_benchmarks():
    resp = client.get("/eval/benchmarks")
    assert resp.status_code == 200
    rows = {d["name"]: d for d in resp.json()["data"]}
    assert set(rows) == {"opportunity", "score", "qa", "performance", "human", "ab", "model_compare"}
    assert rows["opportunity"]["record_count"] == 10
    assert rows["model_compare"]["record_count"] == 20
    assert rows["opportunity"]["source"] == "builtin_demo"


def test_run_opportunity_benchmark():
    resp = client.post("/eval/benchmarks/opportunity/run")
    assert resp.status_code == 200
    data = resp.json()["data"]
    # 内置标注集：10 条、5 条正例、Top-5 命中 4 条
    assert data["metrics"]["total"] == 10
    assert data["metrics"]["positives"] == 5
    assert data["metrics"]["top_k_hits"] == 4
    assert data["metrics"]["precision"] == pytest.approx(0.8, abs=1e-4)
    assert data["metrics"]["recall"] == pytest.approx(0.8, abs=1e-4)
    assert data["benchmark"]["name"] == "opportunity"
    assert data["benchmark"]["source"] == "builtin_demo"
    assert data["run_id"] > 0


def test_run_score_benchmark():
    resp = client.post("/eval/benchmarks/score/run")
    assert resp.status_code == 200
    metrics = resp.json()["data"]["metrics"]
    assert metrics["total"] == 10
    assert metrics["mae"] == pytest.approx(2.9, abs=1e-4)
    assert metrics["within_10_rate"] == pytest.approx(1.0, abs=1e-4)
    assert metrics["objective_accuracy"] == pytest.approx(0.9, abs=1e-4)


def test_run_unknown_benchmark_returns_404():
    resp = client.post("/eval/benchmarks/not-exist/run")
    assert resp.status_code == 404

def test_api_key_guard(monkeypatch):
    """配置 EVAL_API_KEY 后业务接口需 X-API-Key，健康检查免鉴权。"""
    from app import main as main_mod

    monkeypatch.setattr(main_mod.settings, "EVAL_API_KEY", "secret-key")
    assert client.get("/health").status_code == 200
    assert client.get("/datasets").status_code == 401
    assert client.get("/datasets", headers={"X-API-Key": "secret-key"}).status_code == 200
