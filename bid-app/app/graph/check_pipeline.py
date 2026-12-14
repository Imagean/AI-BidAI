"""符合性自查 LangGraph 流水线。

图结构：
    prepare → llm_batch → Send(fanout) → judge×N（并行） → join → confirm(interrupt) → persist → END

- prepare：加载项目要求/企业资料/法条，转为纯 dict state（可序列化，支持 checkpoint）
- llm_batch：单次 LLM 调用批量判定非 formal 项（成本友好），失败返回空 map
- judge：每条要求一个节点，按 judge_type 分流：numeric→calc / formal→rag / 其余→LLM结果或规则兜底
- confirm：require_confirmation=True 且存在 insufficient 项时 interrupt，等待人工裁决后续跑
- persist：落库 CheckResult + 审计日志

checkpoint 采用模块级 MemorySaver（单进程内存），thread_id = check-{project_id}。
"""
import json
import operator
from typing import Annotated, TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph
from langgraph.types import Command, Send, interrupt

from app.core.config import get_settings

settings = get_settings()

checkpointer = MemorySaver()

# project_id -> thread_id 注册表：interrupt 后 resume 需要用同一线程。
# 每次 check/run 生成新 thread（新一轮自查 = 新执行），避免命中历史 checkpoint。
# 单进程内存方案：进程重启后未 resume 的中断失效（生产可换 SqlSaver/RedisSaver）。
import uuid  # noqa: E402

_THREAD_REGISTRY: dict[int, str] = {}


def create_check_thread(project_id: int) -> str:
    thread = f"check-{project_id}-{uuid.uuid4().hex[:8]}"
    _THREAD_REGISTRY[project_id] = thread
    return thread


def get_thread(project_id: int) -> str:
    if project_id not in _THREAD_REGISTRY:
        raise KeyError(f"项目 {project_id} 没有可恢复的 interrupted 检查")
    return _THREAD_REGISTRY[project_id]


class CheckState(TypedDict, total=False):
    project_id: int
    user_id: int
    require_confirmation: bool
    require_signoff: bool
    requirements: list[dict]
    certs: list[dict]
    performances: list[dict]
    staff_certs: list[dict]
    profile: dict | None
    laws: list[dict]
    llm_verdicts: dict
    judged: Annotated[list[dict], operator.add]
    results: list
    mode: str
    summary: dict
    interrupted: bool
    signed: bool
    report_version: int
    tender_text: str  # 招标原文全文（引用回查语料）
    company_corpus: list[str]  # 企业材料文本（证据定位语料）


def _req_dict(r) -> dict:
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
    }


def verify_citation(result: dict, tender_text: str, company_corpus: list[str]) -> dict:
    """双侧引用校验（PRD F6 引用校验节点）：
    - 招标侧：tender_quote 前20字能否在招标原文中回查到 → ok / missing
    - 企业侧：company_evidence 能否在企业材料语料中定位 → ok / missing / n/a（fail/insufficient 无证据属正常）
    校验失败的项在 reason 追加警示，不计入判定结果修改。
    """
    quote_key = (result.get("tender_quote") or "").strip()[:20]
    tender_ok = bool(quote_key) and quote_key in (tender_text or "")

    evidence = (result.get("company_evidence") or "").strip()
    if not evidence:
        company_status = "n/a" if result.get("verdict") in ("fail", "insufficient") else "missing"
    else:
        ev_key = evidence[:20]
        company_status = (
            "ok" if any(ev_key in c or (c and c in evidence) for c in company_corpus) else "missing"
        )

    warnings = []
    if not tender_ok:
        warnings.append("⚠招标原文引用未回查到")
    if company_status == "missing":
        warnings.append("⚠企业证据未定位到材料")
    if warnings:
        result["reason"] = f"{result.get('reason', '')}（{'，'.join(warnings)}）"
    result["verify"] = {"tender": "ok" if tender_ok else "missing", "company": company_status}
    return result


def build_check_graph(db, user_id: int):
    """按请求编译图（db/user 通过闭包注入，state 保持可序列化）。"""
    from app.services.check import (
        _judge_requirement,
        _llm_check_verdicts,
        _select_law_text,
    )
    from app.api.auth import write_audit
    from app.graph import progress
    from app.models.bidding import (
        CheckResult,
        CompanyCert,
        CompanyPerformance,
        CompanyProfile,
        CompanyStaffCert,
        PrecheckItem,
        RequirementItem,
    )
    from app.models.user import User

    g = StateGraph(CheckState)

    def prepare(state: CheckState) -> dict:
        from app.models.bidding import LawDoc, PrecheckItem, TenderChunk
        from app.models.tender import TenderFile

        pid = state["project_id"]
        requirements = db.query(RequirementItem).filter(RequirementItem.project_id == pid).all()
        certs = db.query(CompanyCert).all()
        performances = db.query(CompanyPerformance).all()
        staff_certs = db.query(CompanyStaffCert).all()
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
        # 招标原文语料：本项目全部文件切片拼接（引用回查用）
        file_ids = [f.id for f in db.query(TenderFile).filter(TenderFile.project_id == pid).all()]
        chunks = db.query(TenderChunk).filter(TenderChunk.file_id.in_(file_ids)).all() if file_ids else []
        tender_text = "\n".join(c.content for c in chunks)
        # formal 预检项：prepare 阶段补齐缺失项（legacy 同步引擎在判定时补，图里提前到这里）
        precheck_names = {p.item_name for p in db.query(PrecheckItem).filter(PrecheckItem.project_id == pid).all()}
        for r in requirements:
            if r.category == "formal":
                name = f"响应：{r.content[:60]}"
                if name not in precheck_names:
                    db.add(PrecheckItem(project_id=pid, item_name=name, auto_check=True, auto_result="unknown"))
                    precheck_names.add(name)
        db.commit()
        laws = [
            {"law_name": law.law_name, "article_no": law.article_no, "content": law.content}
            for law in db.query(LawDoc).all()
        ]
        progress.start(pid, len(requirements))
        return {
            "requirements": [_req_dict(r) for r in requirements],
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
            "laws": laws,
            "precheck_names": sorted(precheck_names),
            "tender_text": tender_text,
            "company_corpus": [f"{c.cert_name} {c.cert_level or ''}" for c in certs]
            + [f"{s.staff_name} {s.cert_name}" for s in staff_certs]
            + [p.project_name for p in performances],
        }

    def llm_batch(state: CheckState) -> dict:
        """单次 LLM 批量判定（排除 formal 与 numeric 项，后两者走确定性路径）。"""
        progress.set_stage(state["project_id"], "llm")
        targets = [
            r
            for r in state["requirements"]
            if r["category"] != "formal" and r.get("judge_type") != "numeric"
        ]
        if not targets or not settings.LLM_API_KEY:
            return {"llm_verdicts": {}, "mode": "rules"}
        verdicts = _llm_check_verdicts(
            [type("P", (), dict(r))() for r in targets],
            state.get("certs", []),
            state.get("performances", []),
            state.get("staff_certs", []),
            state.get("profile"),
        )
        return {"llm_verdicts": verdicts, "mode": "llm+rules" if verdicts else "rules"}

    def fanout(state: CheckState):
        keys = ("project_id", "llm_verdicts", "certs", "performances", "laws", "precheck_names")
        return [
            Send("judge", {"req": r, "state": {k: state[k] for k in keys if k in state}})
            for r in state["requirements"]
        ]

    def judge(payload: dict) -> dict:
        req = type("P", (), dict(payload["req"]))()
        st = payload["state"]
        certs = st.get("certs", [])
        performances = st.get("performances", [])
        precheck_names = set(st.get("precheck_names", []))
        llm_verdicts = st.get("llm_verdicts", {})

        # 数值类要求必须走精确计算路径（PRD F6），formal 走形式检查
        deterministic = req.category == "formal" or req.judge_type == "numeric"
        if not deterministic and req.id in llm_verdicts:
            v = llm_verdicts[req.id]
            verdict, judge_path = v["verdict"], "llm"
            reason, evidence = v["reason"], v["company_evidence"]
        else:
            verdict, judge_path, reason, evidence = _judge_requirement(req, certs, performances, None, precheck_names)

        law_citation = _select_law_text(st.get("laws", []), req.category, req.source_quote or req.content)
        project_id = st.get("project_id")
        if project_id is not None:
            progress.item_done(project_id, verdict)
        return {"judged": [
            {
                "requirement_id": req.id,
                "item_no": req.item_no,
                "verdict": verdict,
                "judge_path": judge_path,
                "reason": reason,
                "tender_quote": req.source_quote,
                "company_evidence": evidence,
                "law_citation": law_citation,
            }
        ]}

    def confirm(state: CheckState) -> dict:
        progress.set_stage(state["project_id"], "confirm")
        results = [dict(r) for r in state["judged"]]
        pending = [r for r in results if r["verdict"] == "insufficient"]
        if state.get("require_confirmation") and pending:
            progress.set_stage(state["project_id"], "confirm", "waiting_human")
            decisions = interrupt({"pending_items": pending})
            # 人工裁决：{requirement_id: {"verdict": ..., "reason": ...}}
            for r in results:
                d = (decisions or {}).get(str(r["requirement_id"])) or (decisions or {}).get(r["requirement_id"])
                if d and r["verdict"] == "insufficient" and d.get("verdict") in {"pass", "partial", "fail"}:
                    r["verdict"] = d["verdict"]
                    r["judge_path"] = "human"
                    r["reason"] = d.get("reason") or "人工裁决"
        return {"results": results, "interrupted": bool(pending) and state.get("require_confirmation", False)}

    def verify(state: CheckState) -> dict:
        """引用校验节点：逐条回查双侧证据（招标原文页码定位 + 企业材料定位）。"""
        progress.set_stage(state["project_id"], "verify")
        results = [
            verify_citation(dict(r), state.get("tender_text", ""), state.get("company_corpus", []))
            for r in state["results"]
        ]
        warned = sum(1 for r in results if "missing" in r["verify"].values())
        return {"results": results, "verify_warnings": warned}

    def persist(state: CheckState) -> dict:
        progress.set_stage(state["project_id"], "persist")
        results = state["results"]
        db.query(CheckResult).filter(CheckResult.project_id == state["project_id"]).delete()
        summary = {"total": 0, "pass": 0, "partial": 0, "fail": 0, "insufficient": 0}
        user = db.get(User, state["user_id"])
        for r in results:
            verify = r.get("verify") or {}
            db.add(
                CheckResult(
                    project_id=state["project_id"],
                    requirement_id=r["requirement_id"],
                    verdict=r["verdict"],
                    judge_path=r["judge_path"],
                    reason=r["reason"],
                    tender_quote=r["tender_quote"],
                    company_evidence=r["company_evidence"],
                    law_citation=r.get("law_citation", ""),
                    citation_ok=verify.get("tender") == "ok" and verify.get("company") in ("ok", "n/a"),
                    human_confirmed=r.get("judge_path") == "human",
                )
            )
            summary["total"] += 1
            summary[r["verdict"]] += 1
        db.commit()
        summary = dict(summary)
        summary["verify_warnings"] = state.get("verify_warnings", 0)
        from app.api.bidding import _sync_project_tasks

        _sync_project_tasks(db, state["project_id"])
        write_audit(db, user, "run", "check_result",
                    f"项目 {state['project_id']} 符合性自查（{state['mode']}）：{summary}")
        progress.finish(state["project_id"], summary)
        return {"summary": summary}

    def signoff(state: CheckState) -> dict:
        """报告签发节点：require_signoff 时 interrupt，人工确认后固化报告快照。"""
        if not state.get("require_signoff"):
            return {"signed": False}
        progress.set_stage(state["project_id"], "sign", "waiting_human")
        decision = interrupt(
            {
                "stage": "signoff",
                "message": "自查报告已生成，请确认后签发",
                "summary": state.get("summary", {}),
            }
        )
        if not decision or decision.get("action") != "sign":
            return {"signed": False}
        from app.models.bidding import CheckReport, CheckResult

        rows = (
            db.query(CheckResult)
            .filter(CheckResult.project_id == state["project_id"])
            .order_by(CheckResult.id)
            .all()
        )
        latest = (
            db.query(CheckReport)
            .filter(CheckReport.project_id == state["project_id"])
            .order_by(CheckReport.version.desc())
            .first()
        )
        version = (latest.version + 1) if latest else 1
        user = db.get(User, state["user_id"])
        db.add(
            CheckReport(
                project_id=state["project_id"],
                version=version,
                signed_by=decision.get("signed_by") or (user.username if user else ""),
                model_name="gateway" if settings.LLM_API_KEY else "rules",
                summary_json=json.dumps(state.get("summary", {}), ensure_ascii=False),
                results_json=json.dumps(
                    [
                        {
                            "requirement_id": r.requirement_id,
                            "verdict": r.verdict,
                            "judge_path": r.judge_path,
                            "law_citation": r.law_citation,
                            "citation_ok": bool(r.citation_ok),
                        }
                        for r in rows
                    ],
                    ensure_ascii=False,
                ),
                note=str(decision.get("note") or "")[:255],
            )
        )
        db.commit()
        write_audit(db, user, "sign", "check_report", f"项目 {state['project_id']} 签发自查报告 v{version}")
        return {"signed": True, "report_version": version}

    g.add_node("prepare", prepare)
    g.add_node("llm_batch", llm_batch)
    g.add_node("judge", judge)
    g.add_node("confirm", confirm)
    g.add_node("verify", verify)
    g.add_node("persist", persist)
    g.add_node("signoff", signoff)
    g.set_entry_point("prepare")
    g.add_edge("prepare", "llm_batch")
    g.add_conditional_edges("llm_batch", fanout, ["judge"])
    g.add_edge("judge", "confirm")
    g.add_edge("confirm", "verify")
    g.add_edge("verify", "persist")
    g.add_edge("persist", "signoff")
    g.add_edge("signoff", END)
    return g.compile(checkpointer=checkpointer)


__all__ = ["build_check_graph", "checkpointer", "Command"]
