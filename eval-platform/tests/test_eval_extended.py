"""扩展评测指标测试（PRD F18）：商机/评分/问答/性能/人工/A-B/模型对比。"""
import os
import tempfile

_TMP = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_TMP.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_TMP.name}"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

client = TestClient(app)


def test_opportunity_metrics():
    resp = client.post(
        "/eval/opportunity/run",
        json={
            "top_k": 2,
            "records": [
                {"title": "A", "expected_worthy": True, "predicted_score": 90},
                {"title": "B", "expected_worthy": False, "predicted_score": 80},
                {"title": "C", "expected_worthy": True, "predicted_score": 70},
            ],
        },
    )
    assert resp.status_code == 200
    m = resp.json()["data"]["metrics"]
    assert m["top_k_hits"] == 1
    assert m["precision"] == 0.5
    assert m["recall"] == 0.5
    assert m["f1"] == 0.5


def test_score_metrics():
    resp = client.post(
        "/eval/score/run",
        json={
            "records": [
                {"expected_total": 80, "actual_total": 85, "expected_objective": 50, "actual_objective": 50},
                {"expected_total": 90, "actual_total": 105, "expected_objective": 30, "actual_objective": 25},
            ]
        },
    )
    m = resp.json()["data"]["metrics"]
    assert m["mae"] == 10.0
    assert m["within_10_rate"] == 0.5
    assert m["objective_accuracy"] == 0.5


def test_qa_metrics():
    resp = client.post(
        "/eval/qa/run",
        json={
            "records": [
                {"expected_sources": ["S1"], "retrieved_sources": ["S2", "S1"], "answer_cited": True},
                {"expected_sources": ["S3"], "retrieved_sources": ["S4"], "answer_cited": False},
            ]
        },
    )
    m = resp.json()["data"]["metrics"]
    assert m["hit_at_5"] == 0.5
    assert m["citation_faithfulness"] == 0.5


def test_performance_metrics():
    resp = client.post(
        "/eval/performance/run",
        json={
            "records": [
                {"stage": "parse", "duration_ms": 100, "target_ms": 200},
                {"stage": "check", "duration_ms": 300, "target_ms": 200},
            ]
        },
    )
    m = resp.json()["data"]["metrics"]
    assert m["within_target_rate"] == 0.5
    assert m["p50_ms"] == 100
    assert m["p95_ms"] == 300


def test_human_and_ab_metrics():
    resp = client.post(
        "/eval/human/run",
        json={"records": [{"score": 80, "max_score": 100}, {"score": 45, "max_score": 50}]},
    )
    m = resp.json()["data"]["metrics"]
    assert m["avg_score"] == 62.5
    assert m["avg_ratio"] == 0.85

    resp = client.post(
        "/eval/ab/run",
        json={"records": [{"variant": "A", "metric": 0.8}, {"variant": "A", "metric": 0.9},
                          {"variant": "B", "metric": 0.7}, {"variant": "B", "metric": 0.6}]},
    )
    m = resp.json()["data"]["metrics"]
    assert m["best_variant"] == "A"
    assert m["diff"] == 0.2


def test_model_compare_metrics():
    resp = client.post(
        "/eval/model-compare/run",
        json={
            "records": [
                {"model": "base", "expected": "pass", "actual": "pass"},
                {"model": "base", "expected": "fail", "actual": "pass"},
                {"model": "base", "expected": "partial", "actual": "partial"},
                {"model": "ft", "expected": "pass", "actual": "pass"},
                {"model": "ft", "expected": "fail", "actual": "fail"},
                {"model": "ft", "expected": "partial", "actual": "fail"},
            ]
        },
    )
    m = resp.json()["data"]["metrics"]
    assert m["models"]["base"]["agreement"] == 0.6667
    assert m["models"]["ft"]["agreement"] == 0.6667
