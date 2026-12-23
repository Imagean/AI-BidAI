"""标书应答草稿生成服务（API 路由与后台任务共用）。"""
import os
from concurrent.futures import ThreadPoolExecutor

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core import llm
from app.core.audit import write_audit
from app.core.config import get_settings
from app.core.locks import draft_version_lock
from app.core.ownership import filter_by_owner
from app.core.platform_config import get_config_value
from app.models.bidding import AnswerAsset, BidDraft, CheckResult, RequirementItem
from app.models.tender import TenderProject

settings = get_settings()
# 逐条草稿的并行度：每条要求需 1 次 RAG + 1 次 LLM，串行耗时随要求数线性增长
DRAFT_WORKERS = max(1, min(8, int(os.getenv("BIDAI_DRAFT_WORKERS", "4"))))

DRAFT_PROMPT = """你是投标文件编写专家。请针对下面的招标要求，写一段点对点应答草稿（150~250字）。

要求：
1. 先确认理解该要求，再说明我方满足情况；
2. 引用给定【我方证据】，不得编造未提供的材料；
3. 结尾给出明确承诺（如“完全响应”“按招标文件要求执行”）；
4. 若判定为 partial（部分符合），改为写一段澄清说明框架，说明已具备什么、缺什么、拟如何补充；
5. 只输出应答正文，不要标题、不要解释。

【招标要求】{content}
【判定】{verdict}（{reason}）
【我方证据】{evidence}
【可参考历史应答】{asset}"""


def _asset_text_from_hits(hits: list, allowed_assets: dict) -> str:
    """从向量命中结果中取归属内的中标历史应答；归属字典由主线程预取，避免跨线程访问 Session。"""
    if not hits:
        return ""
    try:
        asset_id = int(str(hits[0].get("id") or "").replace("asset-", ""))
    except (TypeError, ValueError):
        return ""
    owned = allowed_assets.get(asset_id)
    if owned is not None and owned.won:
        return f"历史中标应答「{owned.title}」：{owned.content[:200]}"
    return ""


def _build_draft_content(
    r, req, answer_templates: dict, allowed_assets: dict, model: str
) -> tuple[str, str, str]:
    """纯计算：模板 + 资产 RAG + LLM 组合；不触碰数据库 Session，可在线程池并行。"""
    verdict_text = "已完成满足" if r.verdict == "pass" else "基本满足"
    template = answer_templates.get(req.category) or "针对贵方第{item_no}项要求：{requirement}。我方{verdict_text}，并承诺按要求执行。"
    try:
        content = template.format(item_no=req.item_no, requirement=req.content, verdict_text=verdict_text)
    except (KeyError, IndexError, ValueError):
        content = f"针对贵方第{req.item_no}项要求：{req.content}。我方{verdict_text}，并承诺按要求执行。"
    source = "template"
    llm_model_name = ""
    evidence_text = (r.company_evidence or "").strip()
    from app.rag import query as rag_query

    asset_text = _asset_text_from_hits(
        rag_query("assets", req.content, n=1, min_similarity=0.4), allowed_assets
    )
    if model != "template" and (settings.LLM_API_KEY or model == "finetune"):
        kwargs: dict = {"timeout": 90.0, "scene": "draft"}
        if model == "finetune":
            kwargs["provider"] = "local"
        elif model == "api":
            kwargs["provider"] = "api"
        meta: dict = {}
        llm_text = llm.llm_chat(
            DRAFT_PROMPT.format(
                content=req.content[:500],
                verdict=r.verdict,
                reason=(r.reason or "")[:100],
                evidence=(r.company_evidence or "未提供")[:300],
                asset=asset_text or "无",
            ),
            meta=meta,
            **kwargs,
        )
        if llm_text and len(llm_text.strip()) >= 20:
            return llm_text.strip(), ("finetune" if model == "finetune" else "llm"), str(meta.get("model") or "")
    if r.verdict == "partial":
        content = (
            "澄清说明框架：\n"
            f"1. 已具备：{evidence_text or '企业现有资料'}\n"
            f"2. 尚缺/待澄清：{r.reason or '相关证明材料尚需补充'}\n"
            "3. 拟补充措施：我方将在答疑/补遗阶段提交上述证明材料并作书面澄清。\n"
            f"应答要点：{content}"
        )
    elif evidence_text and "我方证据" not in content:
        content = f"{content}（我方证据：{evidence_text}）"
    if asset_text:
        source = "asset"
        content += f"\n参考{asset_text}"
    return content, source, llm_model_name


def drafts_generate_service(
    pid: int, new_version: bool, model: str, user, db: Session
) -> dict:
    """按项目串行化版本号计算与落库，避免并发生成撞版本（PRD F11）。"""
    with draft_version_lock(pid):
        return _drafts_generate_locked(pid, new_version, model, user, db)


def _drafts_generate_locked(
    pid: int, new_version: bool, model: str, user, db: Session
) -> dict:
    """生成应答草稿，支持切换模板/云端/微调文风模型（PRD F9）。"""
    project = db.get(TenderProject, pid)
    if project is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    results = (
        db.query(CheckResult)
        .filter(CheckResult.project_id == pid, CheckResult.verdict.in_(["pass", "partial"]))
        .all()
    )
    all_drafts = db.query(BidDraft).filter(BidDraft.project_id == pid).all()
    existing_req_ids = {d.requirement_id for d in all_drafts if d.requirement_id is not None}
    latest_version = max((d.version for d in all_drafts), default=0)
    target_version = latest_version + 1 if new_version else (latest_version or 1)
    answer_templates = {
        str(t.get("category")): str(t.get("template") or "")
        for t in (get_config_value(db, "answer_templates") or [])
        if isinstance(t, dict) and t.get("category")
    }
    # 主线程一次性预取归属内历史资产：并行任务只读此字典，不触碰 SQLAlchemy Session
    allowed_assets = {
        a.id: a
        for a in filter_by_owner(db.query(AnswerAsset), AnswerAsset.owner_id, user).all()
    }
    pending: list[tuple] = []
    for r in results:
        if not new_version and r.requirement_id in existing_req_ids:
            continue
        req = db.get(RequirementItem, r.requirement_id)
        if req is None:
            continue
        pending.append((r, req))
        existing_req_ids.add(r.requirement_id)

    def _compute(item):
        r, req = item
        return r, req, _build_draft_content(r, req, answer_templates, allowed_assets, model)

    workers = min(DRAFT_WORKERS, len(pending))
    if workers <= 1:
        computed = [_compute(item) for item in pending]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            computed = list(pool.map(_compute, pending))

    created = 0
    sources: dict[str, int] = {}
    for r, req, (content, source, llm_model_name) in computed:
        record_model = llm_model_name if source in ("llm", "finetune") else source
        db.add(
            BidDraft(
                project_id=pid,
                requirement_id=req.id,
                content=content,
                version=target_version,
                source=source,
                model_name=record_model,
            )
        )
        created += 1
        sources[source] = sources.get(source, 0) + 1
    db.commit()
    write_audit(
        db, user, "create", "bid_draft",
        f"项目 {pid} 生成草稿 {created} 段（版本 v{target_version}，模型 {model}）",
    )
    return {
        "created": created,
        "version": target_version,
        "new_version": new_version,
        "model": model,
        "sources": sources,
    }
