"""评分测算与多方案对比路由。"""

import json
import re
from datetime import date

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.api.bidding._shared import new_router, settings
from app.services.project_access import get_project
from app.core import llm
from app.core.deps import get_current_user
from app.core.llm import parse_llm_object
from app.core.money import parse_amount_wan
from app.core.ownership import parse_owner_id
from app.core.platform_config import get_config_value
from app.db.session import get_db
from app.models.bidding import (
    CompanyCert,
    CompanyPerformance,
    CompanyProfile,
    CompanyStaffCert,
    PrecheckPrice,
    ScoreCalc,
    ScoreItem,
    ScoreModel,
    ScoreScenario,
    TenderChunk,
)
from app.models.tender import TenderFile, TenderProject
from app.models.user import User
from app.schemas.common import ApiResponse
from app.services.check import CERT_LEVELS, valid_performances

router = new_router()


def _upsert_score_model(db, project_id: int, name: str) -> ScoreModel:
    """原地更新评分模型（保留 id 以免级联删除历史 ScoreCalc），仅清空并重建其条目。"""
    from app.models.bidding import ScoreItem

    model = db.query(ScoreModel).filter(ScoreModel.project_id == project_id).first()
    if model is None:
        model = ScoreModel(project_id=project_id, name=name)
        db.add(model)
        db.flush()
    else:
        model.name = name
        db.query(ScoreItem).filter(ScoreItem.score_model_id == model.id).delete(
            synchronize_session=False
        )
        db.flush()
        # bulk delete 不会同步已加载的 ORM relationship；让下次访问 model.items 重新查询，
        # 避免 score_calc 用上一轮的旧条目计分。
        db.expire(model, ["items"])
    return model


class ScoreItemIn(BaseModel):
    item_name: str = Field(min_length=1, max_length=128)
    max_score: float = Field(ge=0)
    score_type: str = Field(default="objective", pattern="^(objective|subjective)$")
    rule_json: str = Field(default="{}", max_length=2000)
    score_type_extra: str | None = Field(default=None, max_length=255)


class ScoreModelIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    items: list[ScoreItemIn] = Field(min_length=1)


@router.put("/projects/{project_id}/score-model", response_model=ApiResponse)
def put_score_model(
    project_id: int,
    body: ScoreModelIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    get_project(db, project_id, user)
    model = _upsert_score_model(db, project_id, body.name)
    for item in body.items:
        db.add(
            ScoreItem(
                score_model_id=model.id,
                item_name=item.item_name,
                max_score=item.max_score,
                score_type=item.score_type,
                rule_json=item.rule_json,
                score_type_extra=item.score_type_extra,
            )
        )
    db.commit()
    write_audit(db, user, "update", "score_model", f"保存项目 {project_id} 评分模型（{len(body.items)} 项）")
    return ApiResponse(data={"id": model.id, "items": len(body.items)})


def _estimate_subjective(item: ScoreItem, db: Session, allowed_materials: set[str]) -> tuple[float, float, str]:
    """主观分 LLM 预估 + RAG 匹配度回退，返回 (比例下界, 比例上界, 说明)，比例∈[0,1]。

    - LLM 可用：基于企业材料摘要预估区间 + 归因解释；
    - 回退：企业侧向量库语义匹配度 → base_ratio = 0.5 + 0.5*top_sim（无命中 0.3）；
    - RAG 命中仅保留正文命中当前项目归属人材料名的文档，避免跨租户材料进入评分证据。
    """
    from app.rag import query as rag_query

    extra = (item.score_type_extra or "").strip()
    query_text = f"{item.item_name} {extra} 评分标准：我方应满足的能力与材料"
    hits = rag_query("company", query_text, n=3, min_similarity=0.35)
    hits = [h for h in hits if any(name and name in (h.get("document") or "") for name in allowed_materials)]
    fallback_ratio = round(0.5 + 0.5 * hits[0]["similarity"], 2) if hits else 0.3
    materials = "\n".join(f"- {h['document'][:60]}" for h in hits) or "-（企业资料库无相关材料）"

    if settings.LLM_API_KEY:
        prompt = (
            "你是评标专家。根据【企业资料】评估主观评分项的预期得分比例（0-1 小数区间）。\n"
            '只输出JSON：{"est_min": 0.0, "est_max": 1.0, "reason": "60字内归因"}\n'
            f"【评分项】{item.item_name}（满分 {item.max_score:g}）{('评分标准：' + extra) if extra else ''}\n"
            f"【企业资料】\n{materials}"
        )
        raw = llm.llm_chat(prompt, timeout=60.0, scene="score")
        obj = parse_llm_object(raw)
        if obj:
            try:
                lo = min(max(float(obj.get("est_min", fallback_ratio)), 0.0), 1.0)
                hi = min(max(float(obj.get("est_max", fallback_ratio)), lo), 1.0)
                reason = str(obj.get("reason", ""))[:80]
                return lo, hi, f"LLM 预估归因：{reason}" if reason else "LLM 预估"
            except (ValueError, TypeError):
                pass
    ratio = fallback_ratio
    note = (
        f"企业资料库语义匹配度 {hits[0]['similarity']:.2f}（命中 {len(hits)} 条材料）"
        if hits
        else "企业资料库未匹配到相关材料，按低分预估"
    )
    return round(ratio * 0.85, 2), ratio, f"规则预估（RAG）：{note}"


CERT_LEVEL_RANK = {level: idx for idx, level in enumerate(CERT_LEVELS)}


def _score_improvement_advice(item_name: str, note: str = "") -> str:
    """按失分类型给出可执行改进建议（PRD F7 失分点清单）。"""
    text = f"{item_name} {note}"
    if any(k in text for k in ("业绩", "合同额", "类似项目")):
        return "补充近三年类似业绩合同与验收材料；数量/金额不足时可考虑联合体响应或引用母公司业绩（须招标文件允许）。"
    if any(k in text for k in ("资质", "证书", "等级")):
        return "核对资质等级与有效期，提前办理升级/延续或补充人员证书；必要时以联合体形式满足资质要求。"
    if any(k in text for k in ("报价", "价格")):
        return "结合最高限价与评标基准价复核报价策略，在保证成本底线前提下优化报价，并确保大小写金额一致。"
    if any(k in text for k in ("人员", "团队")):
        return "补充关键岗位人员证书与社保/在职证明，必要时调整项目团队配置。"
    if any(k in text for k in ("方案", "技术", "服务", "售后")):
        return "围绕评分标准逐项补充针对性方案、实施计划与服务承诺，并附带可验证案例或证明材料。"
    if any(k in text for k in ("财务", "营收", "资产", "资本")):
        return "补充近年审计报告/财务报表等证明材料，核对指标口径与截止年度，必要时提供母公司担保。"
    return "对照评分标准逐项核对证明材料并补齐缺项，必要时在答疑阶段提请澄清评分口径。"


def _score_context(db: Session, project_id: int | None, user: User) -> dict:
    """评分测算所需上下文（按项目归属隔离的企业资料 + 项目预算/已录入报价）。"""
    project = db.get(TenderProject, project_id) if project_id is not None else None
    owner_id = parse_owner_id(getattr(project, "owner_id", None)) if project is not None else parse_owner_id(user.id)
    certs = db.query(CompanyCert).filter(CompanyCert.owner_id == owner_id).all()
    performances = db.query(CompanyPerformance).filter(CompanyPerformance.owner_id == owner_id).all()
    profile = db.query(CompanyProfile).order_by(CompanyProfile.id).first()
    today = date.today()
    valid_levels = [
        c.cert_level for c in certs if not c.valid_until or c.valid_until >= today
    ]
    budget_wan = None
    bid_price_wan = None
    as_of = None
    if project is not None:
        budget_wan = parse_amount_wan(project.budget)
        as_of = project.submit_deadline
    if project_id is not None:
        price_row = db.query(PrecheckPrice).filter(PrecheckPrice.project_id == project_id).first()
        if price_row is not None and price_row.amount:
            bid_price_wan = round(float(price_row.amount) / 10000, 4)
    # F5：评分口径默认按截止日回算近三年有效业绩（无签订日期的历史数据保留）
    valid_perfs = valid_performances(performances, None, as_of, default_years=3)
    return {
        "cert_count": len(certs),
        "perf_count": len(valid_perfs),
        "perf_total_count": len(performances),
        "staff_cert_count": db.query(CompanyStaffCert).filter(CompanyStaffCert.owner_id == owner_id).count(),
        "material_names": sorted(
            {
                *(c.cert_name for c in certs if c.cert_name),
                *(p.project_name for p in performances if p.project_name),
                *(s.cert_name for s in db.query(CompanyStaffCert).filter(CompanyStaffCert.owner_id == owner_id).all() if s.cert_name),
                *(profile.company_name for _ in [0] if profile is not None and profile.company_name),
            }
        ),
        "cert_levels": valid_levels,
        "perf_amounts": [parse_amount_wan(p.contract_amount) or 0.0 for p in valid_perfs],
        "registered_capital": parse_amount_wan(profile.registered_capital if profile else "") or 0.0,
        "revenue": parse_amount_wan(profile.revenue_last_year if profile else "") or 0.0,
        "total_assets": parse_amount_wan(profile.total_assets if profile else "") or 0.0,
        "budget_wan": budget_wan,
        "bid_price_wan": bid_price_wan,
    }


def _calc_score_item(item: ScoreItem, ctx: dict) -> tuple[float, float, str]:
    """客观评分项计分，返回 (得分, 失分, 说明)。支持数量、金额、资质等级与财务阈值。"""
    try:
        rule = json.loads(item.rule_json or "{}")
    except json.JSONDecodeError:
        rule = {}
    metric = rule.get("metric", "")
    if item.score_type != "objective":
        return 0.0, item.max_score, "非客观评分项"

    if metric == "performance_count":
        threshold = float(rule.get("threshold", 1))
        got = item.max_score if ctx["perf_count"] >= threshold else round(item.max_score * ctx["perf_count"] / threshold, 2)
        scope = f"近三年有效业绩 {ctx['perf_count']}/{ctx.get('perf_total_count', ctx['perf_count'])}" if ctx.get("perf_total_count", ctx["perf_count"]) != ctx["perf_count"] else f"业绩数量 {ctx['perf_count']}"
        return got, round(item.max_score - got, 2), f"{scope} / 阈值 {threshold:g}"
    if metric == "cert_count":
        threshold = float(rule.get("threshold", 1))
        got = item.max_score if ctx["cert_count"] >= threshold else round(item.max_score * ctx["cert_count"] / threshold, 2)
        return got, round(item.max_score - got, 2), f"证书数量 {ctx['cert_count']} / 阈值 {threshold:g}"
    if metric == "staff_cert_count":
        threshold = float(rule.get("threshold", 1))
        got = item.max_score if ctx["staff_cert_count"] >= threshold else round(item.max_score * ctx["staff_cert_count"] / threshold, 2)
        return got, round(item.max_score - got, 2), f"人员证书 {ctx['staff_cert_count']} / 阈值 {threshold:g}"
    if metric == "cert_level":
        required = str(rule.get("min_level") or "")
        required_rank = CERT_LEVEL_RANK.get(required)
        best_rank = min(
            (CERT_LEVEL_RANK[lv] for lv in ctx["cert_levels"] if lv in CERT_LEVEL_RANK),
            default=None,
        )
        ok = best_rank is not None and (required_rank is None or best_rank <= required_rank)
        got = item.max_score if ok else 0.0
        return got, round(item.max_score - got, 2), f"现有最高资质等级 {ctx['cert_levels'] or '未登记'} / 要求 {required or '未指定'}"
    if metric in ("performance_amount", "registered_capital", "revenue", "total_assets"):
        threshold = float(rule.get("threshold_wan", rule.get("threshold", 0)))
        actual = (
            sum(ctx["perf_amounts"])
            if metric == "performance_amount"
            else ctx[metric]
        )
        got = item.max_score if threshold and actual >= threshold else (
            round(item.max_score * actual / threshold, 2) if threshold else 0.0
        )
        label = {
            "performance_amount": "业绩合同总额",
            "registered_capital": "注册资本",
            "revenue": "上年营业收入",
            "total_assets": "总资产",
        }[metric]
        return got, round(item.max_score - got, 2), f"{label} {actual:g} 万 / 阈值 {threshold:g} 万"
    if metric == "price_score":
        budget_wan = ctx.get("budget_wan") or 0
        quote_wan = ctx.get("bid_price_wan")
        estimate_note = "已录入报价"
        if not quote_wan:
            quote_wan = budget_wan
            estimate_note = "未录入报价，按项目预算上限估算"
        benchmark_wan = float(rule.get("benchmark_wan") or 0) or budget_wan or quote_wan
        if not quote_wan or not benchmark_wan:
            return 0.0, item.max_score, "缺少报价与预算信息，无法测算报价分，请先录入报价"
        # 低价优先：报价 ≤ 基准价得满分；高于基准价按基准价/报价折算
        ratio = min(1.0, benchmark_wan / quote_wan)
        got = round(item.max_score * ratio, 2)
        note = (
            f"报价 {quote_wan:g} 万 / 基准价 {benchmark_wan:g} 万（{estimate_note}）"
            + ("，报价高于基准价按比例折减" if ratio < 1 else "")
        )
        return got, round(item.max_score - got, 2), note
    return 0.0, item.max_score, f"客观规则 metric={metric or '缺失'} 暂不支持，按0分计，请人工核算"


SCORE_EXTRACT_PROMPT = """你是评标办法结构化专家。从招标文件文本中抽取评分项，输出 JSON：
{{"model_name":"评标办法名称","items":[{{"item_name":"评分项名称","max_score":10,"score_type":"objective|subjective","rule_json":"{{}}","score_type_extra":"评分标准原文摘要"}}]}}

规则：
1. max_score 为该项满分，数字；
2. 能程序化计算的标 objective，rule_json 用以下之一：
   - 业绩数量：{{"metric":"performance_count","threshold":3}}
   - 证书数量：{{"metric":"cert_count","threshold":2}}
   - 人员证书数量：{{"metric":"staff_cert_count","threshold":3}}
   - 资质等级：{{"metric":"cert_level","min_level":"一级"}}
   - 业绩合同总额（万元）：{{"metric":"performance_amount","threshold_wan":1000}}
   - 注册资本（万元）：{{"metric":"registered_capital","threshold_wan":500}}
   - 上年营收（万元）：{{"metric":"revenue","threshold_wan":2000}}
   - 总资产（万元）：{{"metric":"total_assets","threshold_wan":1000}}
   - 投标报价（低价优先折算）：{{"metric":"price_score","benchmark_wan":500}}
3. 其余标 subjective，score_type_extra 写评分标准原文（80字内）；
4. 只抽评分项，不抽资格要求；没有则返回 {{"model_name":"","items":[]}}。

招标文件文本：
{text}"""


@router.post("/projects/{project_id}/score-model/extract", response_model=ApiResponse)
def extract_score_model(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """从招标文件自动抽取评标办法/评分项（PRD F7：评标办法结构化抽取）。"""
    get_project(db, project_id, user)
    if not settings.LLM_API_KEY:
        raise HTTPException(status_code=400, detail="未配置 LLM，无法自动抽取评分办法，请手工录入")
    file_ids = [f.id for f in db.query(TenderFile).filter(TenderFile.project_id == project_id).all()]
    chunks = db.query(TenderChunk).filter(TenderChunk.file_id.in_(file_ids)).all() if file_ids else []
    if not chunks:
        raise HTTPException(status_code=400, detail="请先上传并解析招标文件")
    keywords = re.compile(r"评分|得分|分值|评标|评审|业绩|证书|方案|售后|报价|加分|扣分")
    lines = [c.content for c in chunks if keywords.search(c.content or "")]
    text = "\n".join(lines)[:12000] or "\n".join(c.content for c in chunks)[:12000]
    raw = llm.llm_chat(SCORE_EXTRACT_PROMPT.format(text=text), timeout=180.0, scene="score")
    if not raw:
        raise HTTPException(status_code=502, detail="LLM 抽取失败，请重试或手工录入")
    payload = parse_llm_object(raw)
    if payload is None:
        raise HTTPException(status_code=502, detail="LLM 返回格式异常，请重试或手工录入")

    items = [i for i in (payload.get("items") or []) if isinstance(i, dict) and float(i.get("max_score") or 0) > 0]
    if not items:
        raise HTTPException(status_code=400, detail="未从招标文件中识别到评分项，请手工录入")

    model = _upsert_score_model(db, project_id, str(payload.get("model_name") or "评标办法自动抽取")[:128])
    saved_items = []
    for item in items[:60]:
        score_type = "objective" if item.get("score_type") == "objective" else "subjective"
        rule_json = item.get("rule_json") or "{}"
        if not isinstance(rule_json, str):
            rule_json = json.dumps(rule_json, ensure_ascii=False)
        row = ScoreItem(
            score_model_id=model.id,
            item_name=str(item.get("item_name") or "评分项")[:128],
            max_score=float(item.get("max_score") or 0),
            score_type=score_type,
            rule_json=rule_json[:2000],
            score_type_extra=str(item.get("score_type_extra") or "")[:255],
        )
        db.add(row)
        saved_items.append(
            {
                "item_name": row.item_name,
                "max_score": row.max_score,
                "score_type": row.score_type,
                "rule_json": row.rule_json,
                "score_type_extra": row.score_type_extra,
            }
        )
    db.commit()
    write_audit(db, user, "create", "score_model", f"项目 {project_id} 自动抽取评分项 {len(saved_items)} 条")
    return ApiResponse(
        data={"model_id": model.id, "items": len(saved_items), "model_name": model.name, "score_items": saved_items}
    )


@router.post("/projects/{project_id}/score-model/apply-template", response_model=ApiResponse)
def apply_score_template(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """套用 F16 评分项模板库，快速建立可测算的评分模型（无需 LLM）。"""
    get_project(db, project_id, user)
    templates = [t for t in (get_config_value(db, "score_templates") or []) if isinstance(t, dict)]
    items = [t for t in templates if float(t.get("max_score") or 0) > 0]
    if not items:
        raise HTTPException(status_code=400, detail="评分项模板库为空，请先在配置中心维护")

    model = _upsert_score_model(db, project_id, "评分项模板库")
    saved_items = []
    for item in items[:60]:
        rule = item.get("rule") or {}
        row = ScoreItem(
            score_model_id=model.id,
            item_name=str(item.get("item_name") or "评分项")[:128],
            max_score=float(item.get("max_score") or 0),
            score_type="objective" if item.get("score_type") == "objective" else "subjective",
            rule_json=json.dumps(rule, ensure_ascii=False)[:2000],
            score_type_extra=str(item.get("criteria") or "")[:255],
        )
        db.add(row)
        saved_items.append(
            {
                "item_name": row.item_name,
                "max_score": row.max_score,
                "score_type": row.score_type,
                "rule_json": row.rule_json,
                "score_type_extra": row.score_type_extra,
            }
        )
    db.commit()
    write_audit(db, user, "create", "score_model", f"项目 {project_id} 套用评分模板 {len(saved_items)} 项")
    return ApiResponse(
        data={"model_id": model.id, "items": len(saved_items), "model_name": model.name, "score_items": saved_items}
    )


@router.post("/projects/{project_id}/score-calc", response_model=ApiResponse)
def score_calc(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """LLM + 规则双引擎测算：客观分程序精确计算，主观分 LLM 预估区间（RAG 匹配度回退）。"""
    get_project(db, project_id, user)
    model = db.query(ScoreModel).filter(ScoreModel.project_id == project_id).first()
    if model is None:
        raise HTTPException(status_code=400, detail="请先保存评分模型（PUT score-model）")
    ctx = _score_context(db, project_id, user)

    detail, lost_points = [], []
    total_got, total_min, total_max = 0.0, 0.0, 0.0
    for item in model.items:
        if item.score_type == "subjective":
            lo_ratio, hi_ratio, note = _estimate_subjective(item, db, set(ctx.get("material_names") or []))
            got_min = round(item.max_score * lo_ratio, 2)
            got_max = round(item.max_score * hi_ratio, 2)
            got_mid = round((got_min + got_max) / 2, 2)
            total_min += got_min
            total_got += got_mid
            total_max += item.max_score
            detail.append(
                {
                    "item_name": item.item_name,
                    "max_score": item.max_score,
                    "got": got_mid,
                    "lost": round(item.max_score - got_mid, 2),
                    "est_range": [got_min, got_max],
                    "note": note,
                }
            )
            if item.max_score - got_mid > 0:
                lost_points.append(
                    {
                        "item_name": item.item_name,
                        "lost": round(item.max_score - got_mid, 2),
                        "suggestion": (
                            f"“{item.item_name}”预估 {got_min:g}~{got_max:g} 分（满分 {item.max_score:g}）：{note}；"
                            f"改进建议：{_score_improvement_advice(item.item_name, note)}"
                        ),
                    }
                )
            continue
        got, lost, note = _calc_score_item(item, ctx)
        total_got += got
        total_min += got
        total_max += item.max_score
        detail.append(
            {"item_name": item.item_name, "max_score": item.max_score, "got": got, "lost": lost, "note": note}
        )
        if lost > 0:
            lost_points.append(
                {
                    "item_name": item.item_name,
                    "lost": lost,
                    "suggestion": (
                        f"“{item.item_name}”预计失分 {lost:g} 分：{note}；"
                        f"改进建议：{_score_improvement_advice(item.item_name, note)}"
                    ),
                }
            )
    total_got, total_min, total_max = round(total_got, 2), round(total_min, 2), round(total_max, 2)
    calc = ScoreCalc(
        score_model_id=model.id,
        total_min=total_min,
        total_max=total_max,
        detail_json=json.dumps(detail, ensure_ascii=False),
        lost_points_json=json.dumps(lost_points, ensure_ascii=False),
    )
    db.add(calc)
    db.commit()
    write_audit(db, user, "run", "score_calc", f"项目 {project_id} 评分测算：{total_min}~{total_max}（期望 {total_got}）")
    return ApiResponse(
        data={
            "calc_id": calc.id,
            "total": total_got,
            "total_min": total_min,
            "total_max": total_max,
            "detail": detail,
            "lost_points": lost_points,
        }
    )


class ScenarioAdjustIn(BaseModel):
    item_name: str = Field(min_length=1, max_length=128)
    delta: float = Field(ge=-100, le=100)


class ScenarioIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    adjustments: list[ScenarioAdjustIn] = Field(min_length=1)


@router.post("/projects/{project_id}/score-scenarios", response_model=ApiResponse)
def create_scenario(
    project_id: int,
    body: ScenarioIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """基于最新测算生成策略方案：对指定评分项按 delta 调整得分（clamp 到 [0, 满分]）。"""
    get_project(db, project_id, user)
    model = db.query(ScoreModel).filter(ScoreModel.project_id == project_id).first()
    calc = (
        db.query(ScoreCalc)
        .join(ScoreModel, ScoreCalc.score_model_id == ScoreModel.id)
        .filter(ScoreModel.project_id == project_id)
        .order_by(ScoreCalc.id.desc())
        .first()
    )
    if model is None or calc is None:
        raise HTTPException(status_code=400, detail="请先保存评分模型并运行测算（score-calc）")

    base_detail = json.loads(calc.detail_json or "[]")
    adj_map = {a.item_name: a.delta for a in body.adjustments}
    detail, total = [], 0.0
    for item in base_detail:
        got = float(item.get("got", 0))
        max_score = float(item.get("max_score", 0))
        if item["item_name"] in adj_map:
            got = min(max(got + adj_map[item["item_name"]], 0.0), max_score)
        total += got
        detail.append({**item, "got": round(got, 2), "lost": round(max_score - got, 2)})
    scenario = ScoreScenario(
        project_id=project_id,
        name=body.name,
        base_calc_id=calc.id,
        adjustments_json=json.dumps([{"item_name": a.item_name, "delta": a.delta} for a in body.adjustments], ensure_ascii=False),
        detail_json=json.dumps(detail, ensure_ascii=False),
        total=round(total, 2),
        total_max=round(float(calc.total_max), 2),
    )
    db.add(scenario)
    db.commit()
    write_audit(db, user, "create", "score_scenario", f"项目 {project_id} 新建方案「{body.name}」：{scenario.total}/{scenario.total_max}")
    return ApiResponse(
        data={
            "id": scenario.id,
            "name": scenario.name,
            "base_total": calc.total_min,
            "total": scenario.total,
            "total_max": scenario.total_max,
            "delta": round(scenario.total - calc.total_min, 2),
            "detail": detail,
        }
    )


@router.get("/projects/{project_id}/score-scenarios", response_model=ApiResponse)
def list_scenarios(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    get_project(db, project_id, user)
    calc = (
        db.query(ScoreCalc)
        .join(ScoreModel, ScoreCalc.score_model_id == ScoreModel.id)
        .filter(ScoreModel.project_id == project_id)
        .order_by(ScoreCalc.id.desc())
        .first()
    )
    base_total = calc.total_min if calc else 0.0
    rows = db.query(ScoreScenario).filter(ScoreScenario.project_id == project_id).order_by(ScoreScenario.id.desc()).all()
    return ApiResponse(
        data={
            "base_total": base_total,
            "items": [
                {
                    "id": r.id,
                    "name": r.name,
                    "total": r.total,
                    "total_max": r.total_max,
                    "delta": round(r.total - base_total, 2),
                    "adjustments": json.loads(r.adjustments_json or "[]"),
                }
                for r in rows
            ],
        }
    )


@router.get("/projects/{project_id}/score-calc", response_model=ApiResponse)
def get_score_calc(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    get_project(db, project_id, user)
    calc = (
        db.query(ScoreCalc)
        .join(ScoreModel, ScoreCalc.score_model_id == ScoreModel.id)
        .filter(ScoreModel.project_id == project_id)
        .order_by(ScoreCalc.id.desc())
        .first()
    )
    if calc is None:
        return ApiResponse(data=None, message="尚未测算")
    return ApiResponse(
        data={
            "calc_id": calc.id,
            "total": calc.total_min,  # 兼容旧字段：取区间下界
            "total_min": calc.total_min,
            "total_max": calc.total_max,
            "detail": json.loads(calc.detail_json or "[]"),
            "lost_points": json.loads(calc.lost_points_json or "[]"),
            "created_at": calc.created_at,
        }
    )
