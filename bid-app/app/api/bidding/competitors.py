"""竞对导入与中标率看板路由。"""

from collections import Counter
from datetime import date

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.api.bidding._shared import new_router, settings
from app.services.project_access import get_project
from app.core import llm
from app.core.deps import get_current_user
from app.core.money import AMOUNT_BANDS, amount_band, parse_amount_wan
from app.db.session import get_db
from app.models.bidding import AwardRecord
from app.models.user import User
from app.schemas.common import ApiResponse

router = new_router()


class AwardIn(BaseModel):
    project_name: str = Field(min_length=1, max_length=255)
    winner_name: str = Field(min_length=1, max_length=255)
    amount: str = Field(default="", max_length=64)
    award_date: date | None = None
    region: str = Field(default="", max_length=64)
    industry: str = Field(default="", max_length=64)
    is_demo: bool = False


AWARD_IMPORT_MAX = 500  # 单次导入上限：避免任意登录用户一次性灌入海量记录污染全局看板/放大存储


@router.post("/awards/import", response_model=ApiResponse)
def import_awards(items: list[AwardIn], user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if len(items) > AWARD_IMPORT_MAX:
        raise HTTPException(status_code=413, detail=f"单次最多导入 {AWARD_IMPORT_MAX} 条中标记录")
    for item in items:
        db.add(AwardRecord(**item.model_dump()))
    db.commit()
    write_audit(db, user, "create", "award_record", f"导入中标记录 {len(items)} 条")
    return ApiResponse(data={"imported": len(items)})


@router.get("/competitors/summary", response_model=ApiResponse)
def competitors_summary(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.query(AwardRecord).all()
    grouped: dict[str, dict] = {}
    for r in rows:
        entry = grouped.setdefault(
            r.winner_name, {"winner": r.winner_name, "count": 0, "amounts": [], "is_demo": False}
        )
        entry["count"] += 1
        entry["is_demo"] = entry["is_demo"] or bool(getattr(r, "is_demo", False))
        if r.amount:
            entry["amounts"].append(r.amount)
    summary_list = sorted(grouped.values(), key=lambda x: x["count"], reverse=True)
    if summary_list:
        top = summary_list[0]
        summary_text = (
            f"共分析 {len(rows)} 条中标记录、{len(summary_list)} 家竞对；"
            f"最高频胜出者为「{top['winner']}」（{top['count']} 次），建议重点关注其报价与业绩策略。"
        )
    else:
        summary_text = "暂无中标记录，请先导入数据（POST /api/awards/import）。"
    return ApiResponse(data={"summary_text": summary_text, "competitors": summary_list})


@router.get("/competitors/winrate", response_model=ApiResponse)
def competitors_winrate(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """中标结构分析：行业分布、金额区间分布、头部中标单位份额。"""
    rows = db.query(AwardRecord).all()
    by_industry: dict[str, dict] = {}
    bands = {label: {"band": label, "count": 0, "winners": set(), "amount_sum": 0.0} for _, _, label in AMOUNT_BANDS}
    unknown_amount = 0
    for r in rows:
        ind = (r.industry or "未分类").strip() or "未分类"
        entry = by_industry.setdefault(ind, {"industry": ind, "count": 0, "winners": set(), "amount_sum": 0.0})
        entry["count"] += 1
        entry["winners"].add(r.winner_name)
        wan = parse_amount_wan(r.amount or "")
        if wan is None:
            unknown_amount += 1
        else:
            entry["amount_sum"] += wan
            label = amount_band(wan)
            bands[label]["count"] += 1
            bands[label]["winners"].add(r.winner_name)
            bands[label]["amount_sum"] += wan
    total = len(rows)
    industries = sorted(
        (
            {
                "industry": e["industry"],
                "count": e["count"],
                "share": round(e["count"] / total, 4) if total else 0.0,
                "winner_count": len(e["winners"]),
                "amount_sum_wan": round(e["amount_sum"], 2),
            }
            for e in by_industry.values()
        ),
        key=lambda x: -x["count"],
    )
    band_rows = [
        {
            "band": b["band"],
            "count": b["count"],
            "share": round(b["count"] / total, 4) if total else 0.0,
            "winner_count": len(b["winners"]),
            "amount_sum_wan": round(b["amount_sum"], 2),
        }
        for b in bands.values()
    ]
    top_winners = sorted(
        (
            {
                "winner": w,
                "count": c,
                "share": round(c / total, 4) if total else 0.0,
            }
            for w, c in Counter(r.winner_name for r in rows).items()
        ),
        key=lambda x: -x["count"],
    )[:10]
    return ApiResponse(
        data={
            "total_records": total,
            "unknown_amount": unknown_amount,
            "by_industry": industries,
            "by_amount_band": band_rows,
            "top_winners": top_winners,
        }
    )


def _winner_stats(rows: list[AwardRecord]) -> dict:
    amounts = [w for w in (parse_amount_wan(r.amount or "") for r in rows) if w is not None]
    industries = Counter(r.industry or "未分类" for r in rows)
    regions = Counter(r.region or "未分类" for r in rows)
    return {
        "count": len(rows),
        "amount_min_wan": round(min(amounts), 2) if amounts else None,
        "amount_max_wan": round(max(amounts), 2) if amounts else None,
        "amount_avg_wan": round(sum(amounts) / len(amounts), 2) if amounts else None,
        "industries": [{"name": k, "count": v} for k, v in industries.most_common(5)],
        "regions": [{"name": k, "count": v} for k, v in regions.most_common(5)],
    }


@router.get("/competitors/{winner}", response_model=ApiResponse)
def competitor_profile(winner: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """竞对画像：中标频次、报价区间、优势领域与 AI 竞争态势摘要。"""
    rows = (
        db.query(AwardRecord)
        .filter(AwardRecord.winner_name == winner)
        .order_by(AwardRecord.award_date.desc(), AwardRecord.id.desc())
        .all()
    )
    if not rows:
        raise HTTPException(status_code=404, detail="未找到该竞对的中标记录")
    stats = _winner_stats(rows)
    top_industry = stats["industries"][0]["name"] if stats["industries"] else "未分类"
    rule_summary = (
        f"竞对「{winner}」共中标 {stats['count']} 次，优势领域为{top_industry}"
        + (f"，报价区间 {stats['amount_min_wan']}~{stats['amount_max_wan']} 万元" if stats["amount_min_wan"] is not None else "")
        + (f"，平均报价 {stats['amount_avg_wan']} 万元" if stats["amount_avg_wan"] is not None else "")
        + "。"
    )
    summary = rule_summary
    if settings.LLM_API_KEY:
        prompt = (
            "你是招投标竞争情报分析师。根据竞对中标记录输出 120 字内的竞争态势摘要，"
            "包含优势行业、报价区间、可能的投标策略，不要编造数据。\n"
            f"竞对：{winner}\n中标次数：{stats['count']}\n行业分布：{stats['industries']}\n"
            f"报价区间：{stats['amount_min_wan']}~{stats['amount_max_wan']} 万元，平均 {stats['amount_avg_wan']} 万元\n"
            f"近期项目：{'; '.join(r.project_name for r in rows[:5])}"
        )
        llm_text = llm.llm_chat(prompt, timeout=60.0, scene="opportunity")
        if llm_text:
            summary = llm_text.strip()
    return ApiResponse(
        data={
            "winner": winner,
            "summary": summary,
            **stats,
            "awards": [
                {
                    "id": r.id,
                    "project_name": r.project_name,
                    "amount": r.amount,
                    "amount_wan": parse_amount_wan(r.amount or ""),
                    "award_date": r.award_date.isoformat() if r.award_date else None,
                    "region": r.region,
                    "industry": r.industry,
                    "is_demo": bool(getattr(r, "is_demo", False)),
                }
                for r in rows
            ],
        }
    )


@router.get("/projects/{project_id}/competitor-brief", response_model=ApiResponse)
def project_competitor_brief(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """本次项目竞情简报：同项目历史记录 + 同行业对手与报价分布。"""
    project = get_project(db, project_id, user)
    rows = db.query(AwardRecord).all()
    same_project = [
        r for r in rows if project.name and (project.name in r.project_name or r.project_name in project.name)
    ]
    peer = [r for r in rows if project.industry and (r.industry or "") == project.industry]
    grouped: dict[str, list[AwardRecord]] = {}
    for r in peer:
        grouped.setdefault(r.winner_name, []).append(r)
    peer_winners = []
    for winner, items in grouped.items():
        amounts = [w for w in (parse_amount_wan(i.amount or "") for i in items) if w is not None]
        peer_winners.append(
            {
                "winner": winner,
                "count": len(items),
                "avg_amount_wan": round(sum(amounts) / len(amounts), 2) if amounts else None,
            }
        )
    peer_winners.sort(key=lambda x: -x["count"])
    band_counter = Counter()
    for r in peer:
        wan = parse_amount_wan(r.amount or "")
        if wan is not None:
            band_counter[amount_band(wan)] += 1
    peer_bands = [
        {"band": label, "count": band_counter.get(label, 0)}
        for _, _, label in AMOUNT_BANDS
    ]
    rule_summary = (
        f"本项目历史中标记录 {len(same_project)} 条；"
        f"同行业（{project.industry or '未分类'}）共 {len(peer)} 条中标记录，"
        f"主要对手 {len(peer_winners)} 家"
        + (f"，头部为「{peer_winners[0]['winner']}」（{peer_winners[0]['count']} 次）" if peer_winners else "")
        + "。"
    )
    summary = rule_summary
    if settings.LLM_API_KEY:
        prompt = (
            "你是招投标竞争情报分析师。根据以下数据写 120 字内的本项目竞情简报，"
            "包含主要对手、报价分布与投标策略建议，不要编造数据。\n"
            f"项目：{project.name}\n行业：{project.industry}\n预算：{project.budget}\n"
            f"同项目历史中标：{len(same_project)} 条\n同行业对手：{peer_winners[:5]}\n"
            f"同行业报价区间分布：{peer_bands}"
        )
        llm_text = llm.llm_chat(prompt, timeout=60.0, scene="opportunity")
        if llm_text:
            summary = llm_text.strip()
    return ApiResponse(
        data={
            "summary": summary,
            "project": {"id": project.id, "name": project.name, "industry": project.industry, "budget": project.budget},
            "same_project": [
                {
                    "winner": r.winner_name,
                    "project_name": r.project_name,
                    "amount": r.amount,
                    "award_date": r.award_date.isoformat() if r.award_date else None,
                    "is_demo": bool(getattr(r, "is_demo", False)),
                }
                for r in same_project
            ],
            "peer_winners": peer_winners[:10],
            "peer_amount_bands": peer_bands,
        }
    )
