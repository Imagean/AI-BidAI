"""要求冲突检测（PRD F4 P2）：同主题数值矛盾 → 澄清问题草稿。

规则引擎为主（确定性、可测）：按主题抽取数值并归一化，同主题出现 ≥2 个不同值即冲突；
配置 LLM 时追加语义矛盾检测并与规则结果合并（按主题去重）。
"""
import json
import re

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.deps import get_current_user
from app.db.session import get_db
from app.models.bidding import RequirementConflict, RequirementItem
from app.models.tender import TenderProject
from app.models.user import User
from app.schemas.common import ApiResponse

router = APIRouter(prefix="/api", tags=["conflict"])
settings = get_settings()

# 主题 → (正则, 单位换算到"天/元/百分比"的系数)
TOPIC_RULES: list[tuple[str, str, str]] = [
    ("工期", r"(?:工期|交货期|履约期|服务期)[^。；\n]{0,16}?(\d+(?:\.\d+)?)\s*(个?日历天|天|个月|月|年)", "duration"),
    ("质保期", r"(?:质保期|保修期|质量保证期|免费维护期)[^。；\n]{0,12}?(\d+(?:\.\d+)?)\s*(年|个月|月|天)", "duration"),
    ("投标保证金", r"投标保证金[^。；\n]{0,20}?(\d+(?:\.\d+)?)\s*(万元|元|%)", "money"),
    ("预付款比例", r"(?:预付款|首付款)[^。；\n]{0,12}?(\d+(?:\.\d+)?)\s*%", "percent"),
    ("注册资本", r"注册资本[^。；\n]{0,12}?(\d+(?:\.\d+)?)\s*(万元|元)", "money"),
    ("业绩数量", r"(?:业绩|合同)[^。；\n]{0,12}?(?:不少于|至少|不低于)\s*(\d+)\s*(?:个|项|份)", "count"),
]


def _normalize(unit: str, value: float, kind: str) -> float:
    """单位归一：时长→天，金额→元，比例→百分比数值。"""
    if kind == "duration":
        if "年" in unit:
            return value * 365
        if "月" in unit:
            return value * 30
        return value
    if kind == "money":
        return value * 10000 if "万" in unit else value
    return value


def detect_conflicts_rule(requirements: list[RequirementItem]) -> list[dict]:
    """规则检测：同主题多值 → 冲突。"""
    buckets: dict[str, list[dict]] = {}
    for req in requirements:
        text = req.content or ""
        for topic, pattern, kind in TOPIC_RULES:
            m = re.search(pattern, text)
            if not m:
                continue
            raw_value = float(m.group(1))
            unit = m.group(2) or ""
            norm = _normalize(unit, raw_value, kind)
            buckets.setdefault(topic, []).append(
                {
                    "item_id": req.id,
                    "item_no": req.item_no,
                    "value": f"{m.group(1)}{unit}",
                    "normalized": round(norm, 2),
                    "content": text[:120],
                    "page": req.source_page,
                }
            )
    conflicts = []
    for topic, rows in buckets.items():
        distinct = {r["normalized"] for r in rows}
        if len(distinct) < 2:
            continue
        values = "、".join(sorted({r["value"] for r in rows}))
        nos = "、".join(sorted({r["item_no"] for r in rows}))
        conflicts.append(
            {
                "topic": topic,
                "values": rows,
                "question": (
                    f"招标文件关于「{topic}」的表述存在不一致（{nos} 分别载明：{values}），"
                    f"请明确以哪一处为准及具体数值口径。"
                ),
                "source": "rule",
            }
        )
    return conflicts


CONFLICT_PROMPT = """你是招投标文件审查专家。找出以下要求条款中相互矛盾（同一事项前后不一致）的内容。
只输出JSON数组： [{"topic": "冲突主题", "item_nos": ["R001"], "question": "向招标人提的澄清问题"}]
没有矛盾时输出 []。不要解释或代码块。"""


def _detect_conflicts_llm(requirements: list[RequirementItem]) -> list[dict]:
    """LLM 语义冲突检测（补充规则覆盖不到的情形）；失败返回空。"""
    if not settings.LLM_API_KEY or not requirements:
        return []
    from app.api.bidding import _llm_chat

    lines = [f"{r.item_no}: {r.content[:120]}" for r in requirements[:80]]
    raw = _llm_chat(f"{CONFLICT_PROMPT}\n\n【要求条款】\n" + "\n".join(lines), timeout=120.0, scene="conflict")
    if not raw:
        return []
    start, end = raw.find("["), raw.rfind("]")
    if start < 0 or end <= start:
        return []
    try:
        arr = json.loads(raw[start : end + 1])
    except (ValueError, TypeError):
        return []
    out = []
    for it in arr if isinstance(arr, list) else []:
        if not isinstance(it, dict) or not str(it.get("topic", "")).strip():
            continue
        out.append(
            {
                "topic": str(it["topic"])[:64],
                "values": [],
                "question": str(it.get("question", ""))[:300] or f"请明确「{it['topic']}」的具体要求。",
                "source": "llm",
            }
        )
    return out


@router.post("/projects/{project_id}/conflicts/detect", response_model=ApiResponse)
def detect_conflicts(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """执行冲突检测（规则 + 可选 LLM），结果落库并返回。"""
    if db.get(TenderProject, project_id) is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    requirements = db.query(RequirementItem).filter(RequirementItem.project_id == project_id).all()
    if not requirements:
        raise HTTPException(status_code=400, detail="该项目尚无抽取的要求，请先抽取要求")

    conflicts = detect_conflicts_rule(requirements)
    seen = {c["topic"] for c in conflicts}
    for c in _detect_conflicts_llm(requirements):
        if c["topic"] not in seen:
            conflicts.append(c)
            seen.add(c["topic"])

    db.query(RequirementConflict).filter(RequirementConflict.project_id == project_id).delete()
    for c in conflicts:
        db.add(
            RequirementConflict(
                project_id=project_id,
                topic=c["topic"],
                values_json=json.dumps([{k: v for k, v in row.items() if k != "normalized"} for row in c["values"]], ensure_ascii=False),
                question=c["question"],
                source=c["source"],
            )
        )
    db.commit()
    from app.api.auth import write_audit

    write_audit(db, user, "run", "requirement_conflict", f"项目 {project_id} 冲突检测：{len(conflicts)} 处")
    return ApiResponse(data={"count": len(conflicts), "conflicts": conflicts, "mode": "llm+rule" if settings.LLM_API_KEY else "rule"})


@router.get("/projects/{project_id}/conflicts", response_model=ApiResponse)
def list_conflicts(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if db.get(TenderProject, project_id) is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    rows = db.query(RequirementConflict).filter(RequirementConflict.project_id == project_id).order_by(RequirementConflict.id).all()
    return ApiResponse(
        data={
            "count": len(rows),
            "conflicts": [
                {
                    "id": r.id,
                    "topic": r.topic,
                    "values": json.loads(r.values_json or "[]"),
                    "question": r.question,
                    "source": r.source,
                    "created_at": r.created_at,
                }
                for r in rows
            ],
        }
    )
