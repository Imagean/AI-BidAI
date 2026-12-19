"""符合性自查共享引擎。

LangGraph 流水线（app.graph.check_pipeline）与同步兜底引擎共用同一套
数据装载、LLM 批量判定、单条判定、引用校验、结果落库与报告签发实现，
避免两条执行路径口径漂移（判定、时效、法条、模型标识、签发快照）。
"""
import json
import logging
from types import SimpleNamespace

from app.core.audit import write_audit
from app.core.compliance import COMPLIANCE_DISCLAIMER
from app.core.config import get_settings
from app.core.locks import commit_versioned, sign_lock
from app.integrations.n8n import push_event_async_safe
from app.models.bidding import (
    CheckReport,
    CheckResult,
    CompanyCert,
    CompanyMaterialFile,
    CompanyPerformance,
    CompanyProfile,
    CompanyStaffCert,
    LawDoc,
    PrecheckItem,
    RequirementItem,
    TenderChunk,
)
from app.models.tender import TenderFile, TenderProject
from app.services import check_progress as progress
from app.services.check import (
    JUDGE_PATH_HUMAN,
    JUDGE_PATH_LLM,
    attr_of,
    judge_requirement,
    llm_check_verdicts,
    parse_date_value,
    select_law_text,
    formal_precheck_name,
    llm_eligible_requirement,
    pick_law,
    verify_citation,
)
from app.services.notices import push_notice

settings = get_settings()
logger = logging.getLogger(__name__)


def summarize_verdicts(rows) -> dict:
    """按 verdict 汇总条目计数（ORM 行或判定结果 dict 均适用）。"""
    summary = {"total": 0, "pass": 0, "partial": 0, "fail": 0, "insufficient": 0}
    for r in rows:
        summary["total"] += 1
        verdict = attr_of(r, "verdict")
        summary[verdict] = summary.get(verdict, 0) + 1
    return summary


def resolve_model_name(rows, preferred: str = "") -> str:
    """报告/签发使用的实际模型标识：优先显式值，其次落库结果中的非规则模型，最后按网关配置回退。"""
    rows = list(rows)
    return (
        preferred
        or next((attr_of(r, "model_name", "") for r in rows if attr_of(r, "model_name", "") not in ("", "rules")), "")
        or next((attr_of(r, "model_name", "") for r in rows if attr_of(r, "model_name", "")), "")
        or ("gateway" if settings.LLM_API_KEY else "rules")
    )


def build_report_conclusion(summary: dict) -> dict:
    """报告总体结论（PRD F6）：按不符合/证据不足/部分符合给出风险等级与结论文案。"""
    total = summary.get("total", 0)
    if not total:
        return {"risk_level": "low", "risk_label": "无数据", "text": "暂无自查结果，请先运行符合性自查。"}
    fail = summary.get("fail", 0)
    insufficient = summary.get("insufficient", 0)
    partial = summary.get("partial", 0)
    passed = summary.get("pass", 0)
    if fail:
        return {
            "risk_level": "high",
            "risk_label": "高",
            "text": (
                f"总体结论：不通过。共 {total} 项要求，{passed} 项符合，{fail} 项不符合、"
                f"{insufficient} 项证据不足、{partial} 项部分符合，建议整改不符合项后再递交。"
            ),
        }
    if insufficient:
        return {
            "risk_level": "high",
            "risk_label": "高",
            "text": (
                f"总体结论：存在风险。共 {total} 项要求，{passed} 项符合，"
                f"{insufficient} 项证据不足、{partial} 项部分符合，请人工核实证据不足项并补齐材料。"
            ),
        }
    if partial:
        return {
            "risk_level": "medium",
            "risk_label": "中",
            "text": (
                f"总体结论：基本符合。共 {total} 项要求，{passed} 项符合，{partial} 项部分符合，"
                "建议补充差距说明后递交。"
            ),
        }
    return {
        "risk_level": "low",
        "risk_label": "低",
        "text": f"总体结论：符合。共 {total} 项要求全部符合，可进入签发流程。",
    }


def build_missing_warnings(items: list[dict]) -> list[dict]:
    """报告缺项预警（PRD F6）：不符合与证据不足项。"""
    return [
        {
            "requirement_id": i.get("requirement_id"),
            "item_no": i.get("item_no", ""),
            "verdict": i.get("verdict", ""),
            "content": i.get("tender_quote") or i.get("reason") or "",
            "reason": i.get("reason", ""),
        }
        for i in items
        if i.get("verdict") in ("fail", "insufficient")
    ]


def build_missing_warnings_from_rows(db, rows) -> list[dict]:
    """按 CheckResult 行生成缺项预警（签发快照固化用）。"""
    req_map = load_requirement_map(db, [r.requirement_id for r in rows])
    items = [
        {
            "requirement_id": r.requirement_id,
            "item_no": req_map[r.requirement_id].item_no if r.requirement_id in req_map else "",
            "verdict": r.verdict,
            "tender_quote": r.tender_quote,
            "reason": r.reason,
        }
        for r in rows
    ]
    return build_missing_warnings(items)


def requirement_dict(r) -> dict:
    """要求项转可序列化 dict（同时作为图 state 与判定输入）。"""
    return {
        "id": r.id,
        "item_no": r.item_no,
        "clause_nature": r.clause_nature,
        "category": r.category,
        "content": r.content,
        "source_quote": r.source_quote,
        "source_page": r.source_page,
        "judge_type": r.judge_type,
        "judge_value": r.judge_value,
        "file_id": r.file_id,
    }


def load_laws(db) -> list[dict]:
    """法规库装载（判定引用与报告引用共用）。"""
    return [
        {"law_name": law.law_name, "article_no": law.article_no, "content": law.content}
        for law in db.query(LawDoc).all()
    ]


def load_tender_pages(db, project_id: int) -> list[dict]:
    """招标原文按页装载（引用回查与页码定位共用）。"""
    file_ids = [f.id for f in db.query(TenderFile).filter(TenderFile.project_id == project_id).all()]
    if not file_ids:
        return []
    chunks = db.query(TenderChunk).filter(TenderChunk.file_id.in_(file_ids)).all()
    return [{"page_no": c.page_no, "content": c.content, "file_id": c.file_id} for c in chunks]


def load_company_corpus(db, project_owner_id: int | None) -> list[dict]:
    """企业侧语料：资质证书/人员证书/业绩/通用材料/企业画像（证据定位语料）。

    按项目归属过滤证书/人员证书/业绩（有主项目仅取同 owner；无主项目取 NULL 历史共享数据），
    避免把其他租户材料纳入引用定位语料。每条带 name（材料名）与 text（正文）。
    """
    entries: list[dict] = []
    for c in db.query(CompanyCert).filter(CompanyCert.owner_id == project_owner_id).all():
        entries.append({"name": c.cert_name, "text": f"{c.cert_name} {c.cert_level or ''}"})
    for s in db.query(CompanyStaffCert).filter(CompanyStaffCert.owner_id == project_owner_id).all():
        entries.append({"name": s.cert_name, "text": f"{s.staff_name} {s.cert_name} {s.cert_no or ''}"})
    for p in db.query(CompanyPerformance).filter(CompanyPerformance.owner_id == project_owner_id).all():
        entries.append({"name": p.project_name, "text": f"{p.project_name} {p.contract_amount or ''}"})
    for m in db.query(CompanyMaterialFile).all():
        entries.append({"name": m.file_name, "text": f"{m.file_name} {m.remark or ''}"})
    profile = db.query(CompanyProfile).order_by(CompanyProfile.id).first()
    if profile is not None:
        entries.append(
            {
                "name": profile.company_name or "企业基本信息",
                "text": (
                    f"{profile.company_name or ''} 注册资本 {profile.registered_capital or ''} "
                    f"营业收入 {profile.revenue_last_year or ''} 总资产 {profile.total_assets or ''} "
                    f"员工人数 {profile.employees} 人 银行资信 {profile.bank_credit or ''}"
                ),
            }
        )
    return entries


def load_requirement_map(db, requirement_ids: list[int]) -> dict:
    """要求项按 id 装载（报告与签发快照共用，避免重复查询写法）。"""
    if not requirement_ids:
        return {}
    rows = db.query(RequirementItem).filter(RequirementItem.id.in_(requirement_ids)).all()
    return {r.id: r for r in rows}


def ensure_formal_prechecks(db, project_id: int, requirements: list) -> set[str]:
    """为形式类要求幂等补齐废标预检项，返回项目全部预检项名称集合（唯一写入点）。"""
    precheck_names = {p.item_name for p in db.query(PrecheckItem).filter(PrecheckItem.project_id == project_id).all()}
    added = False
    for r in requirements:
        if attr_of(r, "category") == "formal":
            name = formal_precheck_name(attr_of(r, "content"))
            if name not in precheck_names:
                db.add(PrecheckItem(project_id=project_id, item_name=name, auto_check=True, auto_result="unknown"))
                precheck_names.add(name)
                added = True
    if added:
        db.commit()
    return precheck_names


def prepare_check_context(db, project_id: int) -> dict:
    """自查前装配：补齐形式类废标预检项后装载只读上下文。"""
    requirements = db.query(RequirementItem).filter(RequirementItem.project_id == project_id).all()
    ensure_formal_prechecks(db, project_id, requirements)
    return load_check_context(db, project_id)


def load_check_context(db, project_id: int) -> dict:
    """只读装载一次自查所需的全部上下文（要求/企业资料/法规/原文语料/截止日/预检项）。"""
    project = db.get(TenderProject, project_id)
    project_owner_id = project.owner_id if project is not None else None
    requirements = db.query(RequirementItem).filter(RequirementItem.project_id == project_id).all()
    # 归属隔离：仅取项目归属人的企业资料（无主项目仅管理员可达，取 NULL 历史共享数据）
    certs = db.query(CompanyCert).filter(CompanyCert.owner_id == project_owner_id).all()
    performances = db.query(CompanyPerformance).filter(CompanyPerformance.owner_id == project_owner_id).all()
    staff_certs = db.query(CompanyStaffCert).filter(CompanyStaffCert.owner_id == project_owner_id).all()
    profile_row = db.query(CompanyProfile).order_by(CompanyProfile.id).first()
    profile = (
        {
            "company_name": profile_row.company_name,
            "registered_capital": profile_row.registered_capital,
            "revenue_last_year": profile_row.revenue_last_year,
            "total_assets": profile_row.total_assets,
            "employees": profile_row.employees,
            "bank_credit": profile_row.bank_credit,
        }
        if profile_row
        else None
    )
    # 招标原文语料：本项目全部文件切片（引用回查 + 页码定位）
    tender_pages = load_tender_pages(db, project_id)
    tender_text = "\n".join(p["content"] for p in tender_pages)
    # formal 预检项由 prepare_check_context 统一补齐，这里只读
    precheck_names = {p.item_name for p in db.query(PrecheckItem).filter(PrecheckItem.project_id == project_id).all()}
    material_names = {
        *(c.cert_name for c in certs if c.cert_name),
        *(s.cert_name for s in staff_certs if s.cert_name),
        *(p.project_name for p in performances if p.project_name),
        *(m.file_name for m in db.query(CompanyMaterialFile).all() if m.file_name),
    }
    if profile_row and profile_row.company_name:
        material_names.add(profile_row.company_name)
    return {
        "requirements": [requirement_dict(r) for r in requirements],
        "certs": [
            {"cert_name": c.cert_name, "cert_level": c.cert_level, "valid_until": str(c.valid_until or "")}
            for c in certs
        ],
        "performances": [
            {
                "project_name": p.project_name,
                "contract_amount": p.contract_amount,
                "sign_date": str(p.sign_date or ""),
                "acceptance": bool(p.acceptance),
            }
            for p in performances
        ],
        "staff_certs": [
            {
                "staff_name": s.staff_name,
                "cert_name": s.cert_name,
                "cert_no": s.cert_no,
                "valid_until": str(s.valid_until or ""),
            }
            for s in staff_certs
        ],
        "profile": profile,
        "laws": load_laws(db),
        "precheck_names": sorted(precheck_names),
        "deadline": project.submit_deadline.isoformat() if project and project.submit_deadline else "",
        "tender_text": tender_text,
        "tender_pages": tender_pages,
        "company_corpus": load_company_corpus(db, project_owner_id),
        "company_material_names": sorted(material_names),
    }


def batch_llm_verdicts(requirements: list, ctx: dict) -> tuple[dict, str, str]:
    """单次 LLM 批量判定（仅布尔类要求），返回 (verdicts, mode, model_name)。"""
    targets = [r for r in requirements if llm_eligible_requirement(r)]
    if not targets:
        return {}, "rules", ""
    meta: dict = {}
    verdicts = llm_check_verdicts(
        [SimpleNamespace(**r) if isinstance(r, dict) else r for r in targets],
        ctx.get("certs", []),
        ctx.get("performances", []),
        ctx.get("staff_certs", []),
        ctx.get("profile"),
        meta=meta,
    )
    mode = "llm+rules" if verdicts else "rules"
    model_name = meta.get("model") or ("gateway" if verdicts else "")
    return verdicts, mode, model_name


def judge_one(req, ctx: dict, llm_verdicts: dict, llm_model: str) -> dict:
    """单条判定：按判定口径路由（数值类→calc，文档证明类→rag，布尔类→LLM 批量结论或规则兜底）。

    req 支持 ORM 对象、SimpleNamespace 或 requirement_dict 产出的 dict。
    """
    if isinstance(req, dict):
        req = SimpleNamespace(**req)
    rid = attr_of(req, "id")
    if llm_eligible_requirement(req) and rid in llm_verdicts:
        v = llm_verdicts[rid]
        verdict, judge_path = v["verdict"], JUDGE_PATH_LLM
        reason, evidence = v["reason"], v["company_evidence"]
        model_name = llm_model
    else:
        verdict, judge_path, reason, evidence = judge_requirement(
            req,
            ctx.get("certs", []),
            ctx.get("performances", []),
            None,
            set(ctx.get("precheck_names", [])),
            as_of=parse_date_value(ctx.get("deadline")),
            profile=ctx.get("profile"),
            company_materials=(
                set(ctx["company_material_names"]) if "company_material_names" in ctx else None
            ),
        )
        model_name = "rules"
    category = attr_of(req, "category")
    content = attr_of(req, "source_quote") or attr_of(req, "content")
    return {
        "requirement_id": rid,
        "item_no": attr_of(req, "item_no"),
        "file_id": attr_of(req, "file_id") or None,
        "verdict": verdict,
        "judge_path": judge_path,
        "reason": reason,
        "tender_quote": attr_of(req, "source_quote"),
        "company_evidence": evidence,
        "law_citation": select_law_text(ctx.get("laws", []), category, content),
        "model_name": model_name,
    }


def verify_results(results: list[dict], ctx: dict) -> tuple[list[dict], int]:
    """逐条回查双侧引用（招标原文页码 + 企业材料定位），返回 (带 verify 的结果, 告警数)。"""
    out = [
        verify_citation(
            dict(r),
            ctx.get("tender_text", ""),
            ctx.get("company_corpus", []),
            ctx.get("tender_pages", []),
        )
        for r in results
    ]
    warned = sum(1 for r in out if "missing" in (r.get("verify") or {}).values())
    return out, warned


# 签发快照条目字段（快照构建与 stale 签名共用同一份字段清单）
SNAPSHOT_ITEM_FIELDS = (
    "requirement_id",
    "item_no",
    "requirement_content",
    "verdict",
    "judge_path",
    "reason",
    "tender_quote",
    "company_evidence",
    "law_citation",
    "tender_page",
    "company_material",
    "citation_ok",
    "human_confirmed",
    "model_name",
)
_SNAPSHOT_STR_FIELDS = frozenset(
    {
        "item_no",
        "requirement_content",
        "reason",
        "tender_quote",
        "company_evidence",
        "law_citation",
        "company_material",
        "model_name",
    }
)
_SNAPSHOT_BOOL_FIELDS = frozenset({"citation_ok", "human_confirmed"})


def _normalize_snapshot_value(field: str, value):
    if field in _SNAPSHOT_BOOL_FIELDS:
        return bool(value)
    if field in _SNAPSHOT_STR_FIELDS:
        return value or ""
    return value


def snapshot_item_from_row(r, req_map: dict) -> dict:
    """CheckResult 行转签发快照条目（落库快照与 stale 比对共用同一字段集）。"""
    req = req_map.get(r.requirement_id)
    raw = {
        "requirement_id": r.requirement_id,
        "item_no": req.item_no if req else "",
        "requirement_content": req.content if req else "",
        "verdict": r.verdict,
        "judge_path": r.judge_path,
        "reason": r.reason,
        "tender_quote": r.tender_quote,
        "company_evidence": r.company_evidence,
        "law_citation": r.law_citation,
        "tender_page": r.tender_page,
        "company_material": r.company_material,
        "citation_ok": r.citation_ok,
        "human_confirmed": r.human_confirmed,
        "model_name": r.model_name,
    }
    return {field: _normalize_snapshot_value(field, raw.get(field)) for field in SNAPSHOT_ITEM_FIELDS}


def common_snapshot_fields(snapshot_items: list[dict]) -> tuple:
    """旧版快照可能缺少新增字段：只比较快照中实际存在的字段，避免升级后恒判 stale。"""
    items = [it for it in (snapshot_items or []) if isinstance(it, dict)]
    if not items:
        return SNAPSHOT_ITEM_FIELDS
    return tuple(f for f in SNAPSHOT_ITEM_FIELDS if all(f in it for it in items))


def snapshot_signature(items: list[dict], fields: tuple = SNAPSHOT_ITEM_FIELDS) -> list[tuple]:
    """快照条目签名（按字段清单生成，任一字段变更即视为快照过期 stale）。"""
    return sorted(
        tuple(_normalize_snapshot_value(f, it.get(f)) for f in fields)
        for it in (items or [])
        if isinstance(it, dict)
    )


def snapshot_summary_signature(
    summary: dict,
    include_conclusion: bool = True,
    include_verify_warnings: bool = True,
) -> tuple:
    """快照汇总签名：计数、引用告警与总体结论任一变化均视为过期。

    旧版快照 summary_json 可能没有 verify_warnings / conclusion 字段，
    通过 include_* 开关只比较其实际存在的字段，避免升级后被恒判 stale。
    """
    values: list = [
        summary.get("total", 0),
        summary.get("pass", 0),
        summary.get("partial", 0),
        summary.get("fail", 0),
        summary.get("insufficient", 0),
    ]
    if include_verify_warnings:
        values.append(int(summary.get("verify_warnings") or 0))
    if include_conclusion:
        conclusion = summary.get("conclusion") or {}
        values.append(conclusion.get("risk_level", "") if isinstance(conclusion, dict) else "")
        values.append(conclusion.get("text", "") if isinstance(conclusion, dict) else "")
    return tuple(values)


def persist_results(
    db,
    project_id: int,
    results: list[dict],
    mode: str,
    user,
    model_name: str = "",
) -> dict:
    """覆盖落库 CheckResult 并执行后置任务同步/审计（后置失败不回退已落库结果）。

    人工确认（human_confirmed=True）的结果不被机器重跑/fallback 抹掉；新结果跳过
    这些 requirement，保留人工裁决优先。
    """
    confirmed_reqs = {
        cr.requirement_id
        for cr in db.query(CheckResult)
        .filter(
            CheckResult.project_id == project_id,
            CheckResult.human_confirmed.is_(True),
        )
        .all()
    }
    db.query(CheckResult).filter(
        CheckResult.project_id == project_id,
        CheckResult.human_confirmed.is_(False),
    ).delete(synchronize_session=False)
    for r in results:
        # 人工裁决优先：仅跳过库中已确认的 requirement（避免机器覆盖）；
        # 本次结果里的 human 判定是首次落库机会，必须写入，不能跳过
        if r.get("requirement_id") in confirmed_reqs:
            continue
        verify = r.get("verify") or {}
        db.add(
            CheckResult(
                project_id=project_id,
                requirement_id=r["requirement_id"],
                verdict=r["verdict"],
                judge_path=r["judge_path"],
                reason=r["reason"],
                tender_quote=r.get("tender_quote", ""),
                company_evidence=r.get("company_evidence", ""),
                law_citation=r.get("law_citation", ""),
                tender_page=r.get("tender_page"),
                company_material=str(r.get("company_material") or "")[:255],
                citation_ok=verify.get("tender") == "ok" and verify.get("company") in ("ok", "n/a"),
                human_confirmed=r.get("judge_path") == JUDGE_PATH_HUMAN,
                model_name=r.get("model_name", ""),
            )
        )
    db.commit()
    # 汇总以最终落库（含保留的人工确认项）为准，避免计数与实际结果不一致
    final_rows = db.query(CheckResult).filter(CheckResult.project_id == project_id).all()
    summary = summarize_verdicts(final_rows)
    # verify_warnings 同样从最终落库重算：保留的人工确认行可能 citation_ok=False，
    # 用入参（仅统计本次新结果）会漏算，导致签发快照的 verify_warnings 偏低
    summary["verify_warnings"] = sum(1 for r in final_rows if not r.citation_ok)
    summary["model_name"] = model_name or "rules"
    try:
        from app.services.task_sync import sync_project_tasks

        sync_project_tasks(db, project_id)
    except Exception as exc:  # noqa: BLE001 后置步骤失败不影响已落库结果
        db.rollback()
        logger.warning("自查后同步任务失败（不影响已落库结果）: %s", exc)
    if user is not None:
        try:
            write_audit(db, user, "run", "check_result", f"项目 {project_id} 符合性自查（{mode}）：{summary}")
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            logger.warning("自查审计写入失败（不影响已落库结果）: %s", exc)
    return summary


def run_check_fallback(db, project_id: int, user) -> dict:
    """LangGraph 不可用时的同步兜底执行（与图流水线共用同一套判定/落库逻辑）。"""
    ctx = prepare_check_context(db, project_id)
    progress.start(project_id, len(ctx["requirements"]))
    verdicts, mode, model_name = batch_llm_verdicts(ctx["requirements"], ctx)
    results = []
    for r in ctx["requirements"]:
        result = judge_one(SimpleNamespace(**r), ctx, verdicts, model_name)
        progress.item_done(project_id, result["verdict"])
        results.append(result)
    results, _ = verify_results(results, ctx)
    summary = persist_results(db, project_id, results, mode, user, model_name=model_name)
    progress.finish(project_id, summary)
    return {**summary, "mode": mode}


def sign_check_report(
    db,
    project_id: int,
    user,
    note: str = "",
    signed_by: str = "",
    model_name: str = "",
) -> dict | None:
    """固化自查报告快照（版本递增）：路由手工签发与图 signoff 节点共用。

    快照统一包含：计数汇总、总体结论、缺项预警、免责声明，以及逐条结论/理由/双侧证据/法规引用；
    verify_warnings 一律按当前落库结果统计（含保留的人工确认行），路由与图内同一口径。
    无自查结果时返回 None。
    """
    rows = db.query(CheckResult).filter(CheckResult.project_id == project_id).order_by(CheckResult.id).all()
    if not rows:
        return None
    summary = summarize_verdicts(rows)
    actual_model = resolve_model_name(rows, model_name)
    conclusion = build_report_conclusion(summary)
    missing_warnings = build_missing_warnings_from_rows(db, rows)
    snapshot_summary = {
        **summary,
        "verify_warnings": sum(1 for r in rows if not r.citation_ok),
        "conclusion": conclusion,
        "missing_warnings": missing_warnings,
        "disclaimer": COMPLIANCE_DISCLAIMER,
    }
    req_map = load_requirement_map(db, [r.requirement_id for r in rows])
    signer = signed_by or (user.username if user is not None else "")
    results_json = json.dumps([snapshot_item_from_row(r, req_map) for r in rows], ensure_ascii=False)
    summary_json = json.dumps(snapshot_summary, ensure_ascii=False)
    note_text = str(note or "")[:255]

    def _build(version: int) -> CheckReport:
        return CheckReport(
            project_id=project_id,
            version=version,
            signed_by=signer,
            model_name=actual_model,
            summary_json=summary_json,
            results_json=results_json,
            note=note_text,
        )

    # 单进程短路 + DB 唯一约束冲突重试（跨 worker 安全）
    with sign_lock():
        report, version = commit_versioned(db, CheckReport, project_id, _build)
    if user is not None:
        write_audit(db, user, "sign", "check_report", f"项目 {project_id} 签发自查报告 v{version}")
    return {
        "id": report.id,
        "version": version,
        "signed_by": report.signed_by,
        "model_name": report.model_name,
        "summary": snapshot_summary,  # 返回实际冻结的快照（含 conclusion/verify_warnings/disclaimer）
        "conclusion": conclusion,
        "missing_warnings": missing_warnings,
    }


def refresh_result_after_human(db, result) -> None:
    """人工裁决后重做法规匹配与双侧引用校验（PRD F6），避免沿用原 AI 引用结论。"""
    req = db.get(RequirementItem, result.requirement_id)
    if req is None:
        return
    laws = load_laws(db)
    tender_pages = load_tender_pages(db, result.project_id)
    tender_text = "\n".join(p["content"] for p in tender_pages)
    project = db.get(TenderProject, result.project_id)
    row = verify_citation(
        {
            "verdict": result.verdict,
            "reason": result.reason,
            "tender_quote": result.tender_quote,
            "company_evidence": result.company_evidence,
            "file_id": req.file_id,
        },
        tender_text,
        load_company_corpus(db, project.owner_id if project is not None else None),
        tender_pages,
    )
    result.reason = row["reason"]
    verify = row["verify"]
    result.citation_ok = verify.get("tender") == "ok" and verify.get("company") in ("ok", "n/a")
    result.tender_page = row.get("tender_page")
    result.company_material = str(row.get("company_material") or "")[:255]
    result.law_citation = select_law_text(laws, req.category, req.source_quote or req.content)


def build_signed_report_view(report: CheckReport, rows: list[CheckResult], req_map: dict) -> dict:
    """签发快照视图：返回快照自身结论/缺项预警，并标记当前结果是否已偏离快照。

    一致性比对与签发快照共用同一套字段签名（含条目编号/要求原文/双侧定位/汇总结论），
    任一字段变化即标记 stale，已签发快照本身不做改动。
    """
    try:
        snap_summary = json.loads(report.summary_json or "{}") or {}
    except (TypeError, ValueError):
        snap_summary = {}
    try:
        snap_results = json.loads(report.results_json or "[]") or []
    except (TypeError, ValueError):
        snap_results = []
    base_summary = {k: snap_summary.get(k, 0) for k in ("total", "pass", "partial", "fail", "insufficient")}
    current_summary = summarize_verdicts(rows)
    current_summary["verify_warnings"] = sum(1 for r in rows if not r.citation_ok)
    current_summary["conclusion"] = build_report_conclusion(current_summary)
    current_items = [snapshot_item_from_row(r, req_map) for r in rows]
    # 旧版快照缺少新增字段时只比较其已有字段，避免升级后被恒判 stale
    compared_fields = common_snapshot_fields(snap_results)
    has_snap_conclusion = isinstance(snap_summary.get("conclusion"), dict)
    has_snap_verify = "verify_warnings" in snap_summary
    stale = (
        snapshot_signature(current_items, compared_fields) != snapshot_signature(snap_results, compared_fields)
        or snapshot_summary_signature(current_summary, has_snap_conclusion, has_snap_verify)
        != snapshot_summary_signature(snap_summary, has_snap_conclusion, has_snap_verify)
    )
    return {
        "version": report.version,
        "signed_by": report.signed_by,
        "signed_at": report.signed_at.isoformat() if report.signed_at else None,
        "model_name": report.model_name,
        "note": report.note,
        "summary": base_summary,
        "conclusion": snap_summary.get("conclusion") or build_report_conclusion(base_summary),
        "missing_warnings": snap_summary.get("missing_warnings") or [],
        "stale": stale,
        "item_count": len(snap_results),
    }


def notify_check_done(db, project_id: int, user_id: int, summary: dict) -> None:
    """自查完成：站内通知 + n8n 事件（失败静默）。"""
    project = db.get(TenderProject, project_id)
    bad = summary.get("fail", 0) + summary.get("insufficient", 0)
    push_notice(
        db,
        user_id,
        f"符合性自查完成：{project.name if project else project_id}",
        f"共 {summary.get('total', 0)} 项要求，符合 {summary.get('pass', 0)}、部分 {summary.get('partial', 0)}、"
        f"不符合 {summary.get('fail', 0)}、证据不足 {summary.get('insufficient', 0)}；需处理 {bad} 项。",
        "warning" if bad else "info",
    )
    push_event_async_safe(
        db,
        "check.completed",
        {"project_id": project_id, "project_name": project.name if project else "", "summary": summary},
    )


def build_check_report(db, project_id: int) -> dict:
    """组装自查报告视图：明细、法条引用、双侧统计、缺项预警与最新签发快照 stale 视图。"""
    results = db.query(CheckResult).filter(CheckResult.project_id == project_id).order_by(CheckResult.id).all()
    summary = summarize_verdicts(results)
    req_map = load_requirement_map(db, [r.requirement_id for r in results])
    items = []
    file_names = {
        f.id: f.file_name
        for f in db.query(TenderFile).filter(TenderFile.project_id == project_id).all()
    }
    for r in results:
        req = req_map.get(r.requirement_id)
        items.append(
            {
                "id": r.id,
                "requirement_id": r.requirement_id,
                "item_no": req.item_no if req else "",
                "category": req.category if req else "",
                "requirement_content": req.content if req else "",
                "verdict": r.verdict,
                "judge_path": r.judge_path,
                "reason": r.reason,
                "tender_quote": r.tender_quote,
                "company_evidence": r.company_evidence,
                "tender_page": r.tender_page,
                "company_material": r.company_material or "",
                "human_confirmed": r.human_confirmed,
                "file_id": req.file_id if req else None,
                "file_name": file_names.get(req.file_id) if req else "",
                "source_page": req.source_page if req else None,
            }
        )
    # 法条引用：优先用落库结果，老数据按类别与条款内容重新匹配
    law_cache: dict[tuple[str, str], str] = {}
    row_map = {r.id: r for r in results}
    first_citation = ""
    cited = bilateral = 0
    for item in items:
        row = row_map.get(item["id"])
        citation = row.law_citation if row and row.law_citation else ""
        if not citation:
            # 仅老数据缺法条时才回退实时匹配，避免每次打开报告重复走 RAG
            # 用完整原文作缓存键（截断前缀会让不同条款前缀相同而误复用同一法条）
            key = (item["category"], item["tender_quote"] or "")
            if key not in law_cache:
                law_cache[key] = pick_law(db, item["category"], item["tender_quote"] or "")
            citation = law_cache[key]
        item["law_citation"] = citation
        item["citation_ok"] = bool(row.citation_ok) if row else False
        if item["law_citation"]:
            cited += 1
        if item["citation_ok"]:
            bilateral += 1
        if not first_citation and item["law_citation"]:
            first_citation = item["law_citation"]
    total = len(items)
    report = (
        db.query(CheckReport)
        .filter(CheckReport.project_id == project_id)
        .order_by(CheckReport.version.desc())
        .first()
    )
    return {
        "disclaimer": COMPLIANCE_DISCLAIMER,
        "summary": summary,
        "conclusion": build_report_conclusion(summary),
        "missing_warnings": build_missing_warnings(items),
        "model_name": resolve_model_name(results),
        "law_citation": first_citation,
        "citation_stats": {
            "total": total,
            "law_cited": cited,
            "law_rate": round(cited / total, 4) if total else 0.0,
            "bilateral_ok": bilateral,
            "bilateral_rate": round(bilateral / total, 4) if total else 0.0,
        },
        "signed": build_signed_report_view(report, results, req_map) if report else None,
        "items": items,
    }


def finalize_waiting_human_if_resolved(db, project_id: int) -> None:
    """后台任务等待人工裁决后：全部证据不足项已处理则推进进度为 done。"""
    snapshot = progress.snapshot(project_id)
    if snapshot.get("status") != "waiting_human":
        return
    remaining = (
        db.query(CheckResult)
        .filter(CheckResult.project_id == project_id, CheckResult.verdict == "insufficient")
        .count()
    )
    if remaining:
        return
    rows = db.query(CheckResult).filter(CheckResult.project_id == project_id).all()
    progress.finish(project_id, summarize_verdicts(rows))
