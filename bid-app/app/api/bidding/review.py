"""项目快评路由（风险等级与投/不投建议）。"""

from collections import Counter

from fastapi import Depends
from sqlalchemy.orm import Session

from app.api.bidding._shared import new_router
from app.services.project_access import get_project
from app.core.deps import get_current_user
from app.core.ownership import parse_owner_id
from app.core.platform_config import get_config_value
from app.db.session import get_db
from app.models.bidding import CompanyCert, RequirementItem
from app.models.user import User
from app.schemas.common import ApiResponse
from app.services.check import match_cert

router = new_router()


def _risk_for_star_count(star_count: int, rules: dict | None) -> tuple[str, str, str]:
    """按 F16 风险规则返回 (等级key, 内部短标签, 说明)；规则非法时回退内置三级阈值。"""
    levels: list[tuple[int, str, str, str]] = []
    if isinstance(rules, dict):
        for key, spec in rules.items():
            if not isinstance(spec, dict):
                continue
            try:
                min_count = int(spec.get("min_star_count", 0))
            except (TypeError, ValueError):
                min_count = 0
            levels.append((min_count, str(key), str(spec.get("label") or key), str(spec.get("note") or "")))
    if not levels:
        levels = [
            (3, "high", "高风险", "实质性（★）条款较多，任何一条不满足即废标"),
            (1, "medium", "中风险", "存在实质性条款，须逐条核对"),
            (0, "low", "低风险", "未发现★条款，按普通要求逐项响应即可"),
        ]
    levels.sort(key=lambda x: -x[0])
    for min_count, key, label, note in levels:
        if star_count >= min_count:
            return key, label, note
    key, label, note = levels[-1][1], levels[-1][2], levels[-1][3]
    return key, label, note


@router.get("/projects/{project_id}/quick-review", response_model=ApiResponse)
def quick_review(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    project = get_project(db, project_id, user)
    requirements = db.query(RequirementItem).filter(RequirementItem.project_id == project_id).all()
    certs = (
        db.query(CompanyCert)
        .filter(CompanyCert.owner_id == parse_owner_id(getattr(project, "owner_id", None)))
        .all()
    )
    cat_counts = Counter(r.category for r in requirements)
    star_count = sum(1 for r in requirements if r.clause_nature in ("star", "star_inferred"))

    matched, unmatched = [], []
    for req in requirements:
        if req.category != "qualification":
            continue
        cert = match_cert(req.content, certs)
        (matched if cert else unmatched).append({"id": req.id, "content": req.content[:80]})

    risk_key, risk_label, risk_note = _risk_for_star_count(star_count, get_config_value(db, "risk_rules"))
    risk_level = {"high": "高", "medium": "中", "low": "低"}.get(risk_key, risk_key)

    suggestions = [f"共抽取要求 {len(requirements)} 项，其中实质性条款 {star_count} 项，风险等级：{risk_label}。{risk_note}。"]
    if unmatched:
        suggestions.append(f"有 {len(unmatched)} 项资质要求未匹配到企业证书，请补充资料或人工复核。")
    if cat_counts.get("performance"):
        suggestions.append(f"业绩类要求 {cat_counts['performance']} 项，请核对业绩库数量与合同金额是否达标。")
    suggestions.append("建议先执行符合性自查（check/run），再处理未通过项。")

    # AI 投/不投建议：基于风险等级与资质缺口，给出可解释结论
    qual_total = cat_counts.get("qualification", 0)
    gap_ratio = (len(unmatched) / qual_total) if qual_total else 0.0
    if not requirements:
        advice_key, advice_label, advice_reason = "caution", "谨慎", "尚未抽取到可核验要求，无法判断门槛，请先解析招标文件"
    elif risk_key == "high" and gap_ratio >= 0.5:
        advice_key, advice_label = "avoid", "不建议"
        advice_reason = f"实质性条款 {star_count} 项且资质缺口 {len(unmatched)}/{qual_total}，废标风险高，建议联合体或放弃"
    elif risk_key == "high" or gap_ratio > 0 or len(unmatched) > 0:
        advice_key, advice_label = "caution", "谨慎"
        reasons = []
        if risk_key == "high":
            reasons.append(f"含 {star_count} 项实质性条款")
        if unmatched:
            reasons.append(f"{len(unmatched)} 项资质要求未匹配到证书")
        advice_reason = "；".join(reasons) + "，补齐材料或澄清后再决定"
    else:
        advice_key, advice_label, advice_reason = "recommend", "建议投", "未发现实质性条款与资质缺口，可按正常流程推进"

    core_thresholds = [
        {"category": r.category, "content": r.content[:120], "clause_nature": r.clause_nature}
        for r in requirements
        if r.category in ("qualification", "performance", "finance")
    ][:20]

    return ApiResponse(
        data={
            "project_brief": {
                "name": project.name,
                "tenderer": project.tenderer,
                "region": project.region,
                "industry": project.industry,
                "budget": project.budget,
                "submit_deadline": project.submit_deadline.isoformat() if project.submit_deadline else None,
            },
            "total_requirements": len(requirements),
            "star_count": star_count,
            "category_counts": dict(cat_counts),
            "core_thresholds": core_thresholds,
            "company_match": {"matched": matched, "unmatched": unmatched},
            "risk_level": risk_level,
            "risk_key": risk_key,
            "risk_label": risk_label,
            "ai_advice": {"key": advice_key, "label": advice_label, "reason": advice_reason},
            "suggestion": " ".join(suggestions),
        }
    )
