"""eval-platform 评测中台。

W3 核心：数据集管理 / 抽取评测（字段级匹配 P/R/F1 + 条款性质准确率）/
判定评测（一致率）/ Agent 评测（工具调用成功率 + 任务完成率）/ 历史指标查询。
统一响应格式：{"code": 0, "message": "ok", "data": ...}
"""
import json
import math
import statistics
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from app.core.config import get_settings
from app.db import SessionLocal, init_db
from app.models import EvalDataset, EvalRun

init_db()
settings = get_settings()

app = FastAPI(title="智标 BidAI - 评测中台", version="0.2.0")


@app.middleware("http")
async def api_key_guard(request: Request, call_next):
    """服务级鉴权：配置 EVAL_API_KEY 后，除健康检查外均需 X-API-Key。"""
    if settings.EVAL_API_KEY and request.url.path not in ("/health", "/docs", "/openapi.json", "/redoc"):
        if request.headers.get("X-API-Key") != settings.EVAL_API_KEY:
            return JSONResponse({"code": 401, "message": "unauthorized", "data": None}, status_code=401)
    return await call_next(request)

METRIC_TYPES = (
    "extract",
    "judge",
    "agent",
    "opportunity",
    "score",
    "qa",
    "performance",
    "human",
    "ab",
    "model_compare",
)


@app.get("/health")
def health():
    return {"status": "ok", "service": "eval-platform", "modules": ["数据集管理", "抽取评测", "判定评测", "Agent评测", "商机匹配评测", "评分测算评测", "问答评测", "性能评测", "人工评测", "Prompt A/B", "模型对比"]}


def _round(value: float) -> float:
    return round(float(value), 4)


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(p / 100 * len(ordered)) - 1))
    return ordered[idx]


def _save_run(metrics: dict) -> dict:
    with SessionLocal() as db:
        run = EvalRun(dataset_id=None, metrics_json=json.dumps(metrics, ensure_ascii=False))
        db.add(run)
        db.commit()
        db.refresh(run)
        run_id = run.id
    return {"code": 0, "message": "ok", "data": {"run_id": run_id, "metrics": metrics}}


# ---------- Schemas ----------
class DatasetCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    metric_type: str
    items: list[dict] = Field(default_factory=list)

    @field_validator("metric_type")
    @classmethod
    def _check_metric_type(cls, v: str) -> str:
        if v not in METRIC_TYPES:
            raise ValueError(f"metric_type 必须是 {METRIC_TYPES} 之一")
        return v


class ExtractPredictItem(BaseModel):
    item_no: int | str | None = None
    content: str = ""
    clause_nature: str = ""
    category: str = ""


class ExtractRunRequest(BaseModel):
    dataset_id: int
    predicted: list[ExtractPredictItem] = Field(default_factory=list)
    match_mode: str = "content_contains"


class JudgeRecord(BaseModel):
    expected_verdict: str
    actual_verdict: str


class JudgeRunRequest(BaseModel):
    records: list[JudgeRecord]


class AgentRecord(BaseModel):
    task: str = ""
    tools_expected: list[str] = Field(default_factory=list)
    tools_used: list[str] = Field(default_factory=list)
    completed: bool = False


class AgentRunRequest(BaseModel):
    records: list[AgentRecord]


class OpportunityRecord(BaseModel):
    title: str = ""
    expected_worthy: bool
    predicted_score: float


class OpportunityRunRequest(BaseModel):
    records: list[OpportunityRecord]
    top_k: int = Field(default=10, ge=1, le=1000)


class ScoreRecord(BaseModel):
    expected_total: float
    actual_total: float
    expected_objective: float | None = None
    actual_objective: float | None = None


class ScoreRunRequest(BaseModel):
    records: list[ScoreRecord]


class QARecord(BaseModel):
    expected_sources: list[str] = Field(default_factory=list)
    retrieved_sources: list[str] = Field(default_factory=list)
    answer_cited: bool = False


class QARunRequest(BaseModel):
    records: list[QARecord]


class PerfRecord(BaseModel):
    stage: str = ""
    duration_ms: float
    target_ms: float


class PerfRunRequest(BaseModel):
    records: list[PerfRecord]


class HumanRecord(BaseModel):
    score: float
    max_score: float = 100
    reviewer: str = ""


class HumanRunRequest(BaseModel):
    records: list[HumanRecord]


class ABRecord(BaseModel):
    variant: str
    metric: float


class ABRunRequest(BaseModel):
    records: list[ABRecord]


class ModelCompareRecord(BaseModel):
    model: str
    expected: str
    actual: str


class ModelCompareRunRequest(BaseModel):
    records: list[ModelCompareRecord]


# ---------- 数据集管理 ----------
@app.post("/datasets")
def create_dataset(body: DatasetCreate):
    with SessionLocal() as db:
        row = EvalDataset(
            name=body.name,
            metric_type=body.metric_type,
            items_json=json.dumps(body.items, ensure_ascii=False),
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return {
            "code": 0,
            "message": "ok",
            "data": {
                "id": row.id,
                "name": row.name,
                "metric_type": row.metric_type,
                "item_count": len(body.items),
                "created_at": row.created_at.isoformat() if row.created_at else None,
            },
        }


@app.get("/datasets")
def list_datasets():
    with SessionLocal() as db:
        rows = db.query(EvalDataset).order_by(EvalDataset.id).all()
        data = [
            {
                "id": r.id,
                "name": r.name,
                "metric_type": r.metric_type,
                "item_count": len(json.loads(r.items_json or "[]")),
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
    return {"code": 0, "message": "ok", "data": data}


# ---------- 抽取评测 ----------
@app.post("/eval/extract/run")
def extract_run(body: ExtractRunRequest):
    """与数据集标准答案按 item_no 匹配，内容按包含度判定命中（标准答案内容 ⊆ 预测内容）。"""
    with SessionLocal() as db:
        dataset = db.get(EvalDataset, body.dataset_id)
        if dataset is None:
            raise HTTPException(status_code=404, detail=f"dataset {body.dataset_id} 不存在")
        if dataset.metric_type != "extract":
            raise HTTPException(status_code=400, detail=f"dataset 指标类型为 {dataset.metric_type}，非 extract")
        items = json.loads(dataset.items_json or "[]")
        pred_by_no = {p.item_no: p for p in body.predicted}

        matched, nature_ok = 0, 0
        for gt in items:
            pred = pred_by_no.get(gt.get("item_no"))
            if pred is None:
                continue
            gt_content = (gt.get("content") or "").strip()
            pred_content = (pred.content or "").strip()
            if body.match_mode == "content_contains":
                hit = bool(gt_content) and gt_content in pred_content
            else:  # content_equal
                hit = gt_content == pred_content
            if hit:
                matched += 1
                if (gt.get("clause_nature") or "") == (pred.clause_nature or ""):
                    nature_ok += 1

        total_expected, total_predicted = len(items), len(body.predicted)
        precision = matched / total_predicted if total_predicted else 0.0
        recall = matched / total_expected if total_expected else 0.0
        f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
        nature_acc = nature_ok / matched if matched else 0.0
        metrics = {
            "metric_type": "extract",
            "match_mode": body.match_mode,
            "precision": _round(precision),
            "recall": _round(recall),
            "f1": _round(f1),
            "clause_nature_accuracy": _round(nature_acc),
            "matched": matched,
            "nature_matched": nature_ok,
            "total_expected": total_expected,
            "total_predicted": total_predicted,
        }
        run = EvalRun(dataset_id=dataset.id, metrics_json=json.dumps(metrics, ensure_ascii=False))
        db.add(run)
        db.commit()
        db.refresh(run)
        return {"code": 0, "message": "ok", "data": {"run_id": run.id, "dataset_id": dataset.id, "metrics": metrics}}


# ---------- 判定评测 ----------
@app.post("/eval/judge/run")
def judge_run(body: JudgeRunRequest):
    total = len(body.records)
    agreed = sum(1 for r in body.records if r.expected_verdict == r.actual_verdict)
    metrics = {
        "metric_type": "judge",
        "total": total,
        "agreed": agreed,
        "agreement_rate": _round(agreed / total if total else 0.0),
    }
    with SessionLocal() as db:
        run = EvalRun(dataset_id=None, metrics_json=json.dumps(metrics, ensure_ascii=False))
        db.add(run)
        db.commit()
        db.refresh(run)
        return {"code": 0, "message": "ok", "data": {"run_id": run.id, "metrics": metrics}}


# ---------- Agent 评测 ----------
@app.post("/eval/agent/run")
def agent_run(body: AgentRunRequest):
    total = len(body.records)
    completed = sum(1 for r in body.records if r.completed)
    inter_sum = sum(len(set(r.tools_expected) & set(r.tools_used)) for r in body.records)
    used_sum = sum(len(set(r.tools_used)) for r in body.records)
    expected_sum = sum(len(set(r.tools_expected)) for r in body.records)
    metrics = {
        "metric_type": "agent",
        "total": total,
        "completed": completed,
        "task_completion_rate": _round(completed / total if total else 0.0),
        "tool_call_success_rate": _round(inter_sum / used_sum if used_sum else 0.0),
        "tool_coverage_rate": _round(inter_sum / expected_sum if expected_sum else 0.0),
    }
    with SessionLocal() as db:
        run = EvalRun(dataset_id=None, metrics_json=json.dumps(metrics, ensure_ascii=False))
        db.add(run)
        db.commit()
        db.refresh(run)
        return {"code": 0, "message": "ok", "data": {"run_id": run.id, "metrics": metrics}}


# ---------- 商机匹配评测 ----------
@app.post("/eval/opportunity/run")
def opportunity_run(body: OpportunityRunRequest):
    records = sorted(body.records, key=lambda r: -r.predicted_score)
    positives = sum(1 for r in records if r.expected_worthy)
    k = min(body.top_k, len(records))
    top = records[:k]
    top_pos = sum(1 for r in top if r.expected_worthy)
    precision = top_pos / k if k else 0.0
    recall = top_pos / positives if positives else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    metrics = {
        "metric_type": "opportunity",
        "total": len(records),
        "positives": positives,
        "top_k": k,
        "top_k_hits": top_pos,
        "precision": _round(precision),
        "recall": _round(recall),
        "f1": _round(f1),
    }
    return _save_run(metrics)


# ---------- 评分测算评测 ----------
@app.post("/eval/score/run")
def score_run(body: ScoreRunRequest):
    n = len(body.records)
    diffs = [abs(r.actual_total - r.expected_total) for r in body.records]
    objective_pairs = [
        (r.expected_objective, r.actual_objective)
        for r in body.records
        if r.expected_objective is not None and r.actual_objective is not None
    ]
    objective_ok = sum(1 for e, a in objective_pairs if abs(e - a) < 0.01)
    metrics = {
        "metric_type": "score",
        "total": n,
        "mae": _round(sum(diffs) / n if n else 0.0),
        "rmse": _round(math.sqrt(sum(d * d for d in diffs) / n) if n else 0.0),
        "within_10_rate": _round(sum(1 for d in diffs if d <= 10) / n if n else 0.0),
        "objective_total": len(objective_pairs),
        "objective_accuracy": _round(objective_ok / len(objective_pairs) if objective_pairs else 0.0),
    }
    return _save_run(metrics)


# ---------- 问答评测 ----------
@app.post("/eval/qa/run")
def qa_run(body: QARunRequest):
    n = len(body.records)
    hit5 = 0
    for r in body.records:
        top5 = set(r.retrieved_sources[:5])
        if top5 & set(r.expected_sources):
            hit5 += 1
    cited = sum(1 for r in body.records if r.answer_cited)
    metrics = {
        "metric_type": "qa",
        "total": n,
        "hit_at_5": _round(hit5 / n if n else 0.0),
        "citation_faithfulness": _round(cited / n if n else 0.0),
    }
    return _save_run(metrics)


# ---------- 性能评测 ----------
@app.post("/eval/performance/run")
def performance_run(body: PerfRunRequest):
    durations = [r.duration_ms for r in body.records]
    n = len(durations)
    passed = sum(1 for r in body.records if r.duration_ms <= r.target_ms)
    metrics = {
        "metric_type": "performance",
        "total": n,
        "avg_ms": _round(sum(durations) / n if n else 0.0),
        "p50_ms": _round(_percentile(durations, 50)),
        "p95_ms": _round(_percentile(durations, 95)),
        "within_target_rate": _round(passed / n if n else 0.0),
    }
    return _save_run(metrics)


# ---------- 人工评分回流 ----------
@app.post("/eval/human/run")
def human_run(body: HumanRunRequest):
    n = len(body.records)
    ratios = [(r.score / r.max_score if r.max_score else 0.0) for r in body.records]
    metrics = {
        "metric_type": "human",
        "total": n,
        "avg_score": _round(sum(r.score for r in body.records) / n if n else 0.0),
        "avg_ratio": _round(sum(ratios) / n if n else 0.0),
        "reviewers": len({r.reviewer for r in body.records if r.reviewer}),
    }
    return _save_run(metrics)


# ---------- Prompt / 方案 A/B ----------
@app.post("/eval/ab/run")
def ab_run(body: ABRunRequest):
    groups: dict[str, list[float]] = {}
    for r in body.records:
        groups.setdefault(r.variant, []).append(r.metric)
    summary = {k: {"count": len(v), "avg": _round(sum(v) / len(v))} for k, v in groups.items()}
    variants = sorted(summary, key=lambda k: -summary[k]["avg"])
    best = variants[0] if variants else ""
    second = variants[1] if len(variants) > 1 else ""
    diff = (summary[best]["avg"] - summary[second]["avg"]) if best and second else 0.0
    metrics = {
        "metric_type": "ab",
        "variants": summary,
        "best_variant": best,
        "diff": _round(diff),
    }
    return _save_run(metrics)


# ---------- 模型对比（基座 vs 微调） ----------
@app.post("/eval/model-compare/run")
def model_compare_run(body: ModelCompareRunRequest):
    groups: dict[str, list[bool]] = {}
    for r in body.records:
        groups.setdefault(r.model, []).append(r.expected == r.actual)
    summary = {
        k: {"total": len(v), "correct": sum(v), "agreement": _round(sum(v) / len(v) if v else 0.0)}
        for k, v in groups.items()
    }
    ranked = sorted(summary, key=lambda k: -summary[k]["agreement"])
    metrics = {
        "metric_type": "model_compare",
        "models": summary,
        "best_model": ranked[0] if ranked else "",
    }
    return _save_run(metrics)


# ---------- 内置标注集（F18 标注内容） ----------
BENCH_DIR = Path(__file__).resolve().parent.parent / "data" / "benchmarks"

BENCH_RUNNERS = {
    "opportunity": (OpportunityRunRequest, opportunity_run),
    "score": (ScoreRunRequest, score_run),
    "qa": (QARunRequest, qa_run),
    "performance": (PerfRunRequest, performance_run),
    "human": (HumanRunRequest, human_run),
    "ab": (ABRunRequest, ab_run),
    "model_compare": (ModelCompareRunRequest, model_compare_run),
}


def _load_benchmarks() -> dict[str, dict]:
    result = {}
    if not BENCH_DIR.exists():
        return result
    for path in sorted(BENCH_DIR.glob("*.json")):
        try:
            spec = json.loads(path.read_text(encoding="utf-8"))
            result[path.stem] = spec
        except (ValueError, OSError):
            continue
    return result


@app.get("/eval/benchmarks")
def list_benchmarks():
    data = []
    for name, spec in _load_benchmarks().items():
        data.append(
            {
                "name": name,
                "title": spec.get("title", name),
                "metric_type": spec.get("metric_type", ""),
                "description": spec.get("description", ""),
                "record_count": len(spec.get("records") or []),
                "source": spec.get("source", "builtin_demo"),
            }
        )
    return {"code": 0, "message": "ok", "data": data}


@app.post("/eval/benchmarks/{name}/run")
def run_benchmark(name: str):
    spec = _load_benchmarks().get(name)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"内置标注集 {name} 不存在")
    metric_type = spec.get("metric_type", "")
    if metric_type not in BENCH_RUNNERS:
        raise HTTPException(status_code=400, detail=f"不支持的 metric_type: {metric_type}")
    model_cls, runner = BENCH_RUNNERS[metric_type]
    body = model_cls(**spec)
    result = runner(body)
    result["data"]["benchmark"] = {
        "name": name,
        "title": spec.get("title", name),
        "source": spec.get("source", "builtin_demo"),
    }
    return result


# ---------- 历史指标 ----------
@app.get("/eval/runs")
def list_runs(dataset_id: int | None = None):
    with SessionLocal() as db:
        query = db.query(EvalRun).order_by(EvalRun.id.desc())
        if dataset_id is not None:
            query = query.filter(EvalRun.dataset_id == dataset_id)
        rows = query.limit(200).all()
        data = [
            {
                "id": r.id,
                "dataset_id": r.dataset_id,
                "metrics": json.loads(r.metrics_json or "{}"),
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
    return {"code": 0, "message": "ok", "data": data}
