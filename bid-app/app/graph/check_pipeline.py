"""符合性自查 LangGraph 流水线。

图结构：
    prepare → llm_batch → Send(fanout) → judge×N（并行） → join → confirm(interrupt) → verify → persist → signoff(interrupt) → END

- prepare：装载项目要求/企业资料/法条/原文语料（app.services.check_engine.prepare_check_context）
- llm_batch：单次 LLM 调用批量判定仅布尔类项（排除 formal/numeric/document，成本友好），失败返回空 map
- judge：每条要求一个节点，按 judge_route 分流：formal→废标预检 / numeric→calc / document→rag / 其余→LLM结果或规则兜底
- confirm：require_confirmation=True 且存在 insufficient 项时 interrupt，等待人工裁决后续跑
- verify：逐条回查双侧引用
- persist：落库 CheckResult + 审计日志（与同步兜底共用 persist_results）
- signoff：require_signoff 时 interrupt，确认后固化报告快照（与手工签发共用 sign_check_report）

判定、落库、签发逻辑统一在 app.services.check_engine，避免与同步兜底引擎重复实现。
checkpoint 采用模块级 MemorySaver（单进程内存），thread_id = check-{project_id}-{user_id}-{uuid}。
"""
import operator
import threading
import uuid
from types import SimpleNamespace
from typing import Annotated, TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph
from langgraph.types import Send, interrupt

from app.services import check_progress as progress
from app.services.check import JUDGE_PATH_HUMAN
from app.services.check_engine import (
    batch_llm_verdicts,
    judge_one,
    persist_results,
    prepare_check_context,
    sign_check_report,
    verify_results,
)

checkpointer = MemorySaver()

# project_id -> thread_id 注册表：interrupt 后 resume 需要用同一线程。
# 每次 check/run 生成新 thread（新一轮自查 = 新执行），避免命中历史 checkpoint。
# 单进程内存方案：进程重启后未 resume 的中断失效（生产可换 SqlSaver/RedisSaver）。
# 按 (project_id, user_id) 维度隔离，避免他人对同一项目触发 run 覆盖本人未 resume 的 interrupt；
# 并用锁保护读写，消除并发请求下的竞态。user_id 默认 0 保持单参调用兼容。
_THREAD_REGISTRY: dict[tuple[int, int], str] = {}
# 仍停在 interrupt（confirm/signoff）、等待 resume 的线程集合。
# 由 run_check/handler 在 invoke 返回 __interrupt__ 时登记，resume/sign 收敛后清除。
_ACTIVE_INTERRUPTS: set[str] = set()
_THREAD_LOCK = threading.Lock()


def create_check_thread(project_id: int, user_id: int = 0, force_new: bool = False) -> str:
    """为新一轮自查分配线程；若该 (项目,用户) 仍有未恢复的中断则复用旧线程。

    否则同一用户重复点 check/run 会覆盖 registry，使上一轮 interrupt 无法 resume。
    force_new=True 供调用方在明确要放弃旧中断时开启新线程。
    """
    key = (int(project_id), int(user_id))
    with _THREAD_LOCK:
        existing = _THREAD_REGISTRY.get(key)
        if existing and not force_new and existing in _ACTIVE_INTERRUPTS:
            return existing
        thread = f"check-{project_id}-{user_id}-{uuid.uuid4().hex[:8]}"
        _THREAD_REGISTRY[key] = thread
        return thread


def mark_thread_interrupted(thread_id: str) -> None:
    """登记线程进入待人工裁决状态（invoke 返回 __interrupt__ 时调用）。"""
    with _THREAD_LOCK:
        _ACTIVE_INTERRUPTS.add(thread_id)


def clear_thread_interrupt(thread_id: str) -> None:
    """线程已收敛（resume 完成/放弃）时清除待恢复标记。"""
    with _THREAD_LOCK:
        _ACTIVE_INTERRUPTS.discard(thread_id)


def get_thread(project_id: int, user_id: int = 0) -> str:
    key = (int(project_id), int(user_id))
    with _THREAD_LOCK:
        if key not in _THREAD_REGISTRY:
            raise KeyError(f"项目 {project_id} 的用户 {user_id} 没有可恢复的 interrupted 检查")
        return _THREAD_REGISTRY[key]


class CheckState(TypedDict, total=False):
    project_id: int
    user_id: int
    require_confirmation: bool
    require_signoff: bool
    defer_finish: bool  # 后台任务由 handler 决定最终进度状态（waiting_human 或 done）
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
    tender_pages: list[dict]  # 招标原文按页切片（引用页码定位）
    company_corpus: list[dict]  # 企业材料语料（证据定位：{name, text}）
    company_material_names: list[str]  # 归属内企业材料名集合（RAG 兜底过滤）
    precheck_names: list[str]  # prepare 生成的形式要求预检项名称
    verify_warnings: int  # 引用校验告警数（仅观测；签发一律按落库结果统一统计）
    deadline: str  # 项目递交截止日（ISO，用于业绩时效回算）
    model_name: str  # LLM 实际模型标识（PRD §11）


def build_check_graph(db, user_id: int):
    """按请求编译图（db/user 通过闭包注入，state 保持可序列化）。"""
    from app.models.user import User

    g = StateGraph(CheckState)

    def prepare(state: CheckState) -> dict:
        ctx = prepare_check_context(db, state["project_id"])
        progress.start(state["project_id"], len(ctx["requirements"]))
        return ctx

    def llm_batch(state: CheckState) -> dict:
        """单次 LLM 批量判定（仅布尔类项：排除 formal/numeric/document，后三者走确定性或检索路径）。"""
        progress.set_stage(state["project_id"], "llm")
        verdicts, mode, model_name = batch_llm_verdicts(state["requirements"], state)
        return {"llm_verdicts": verdicts, "mode": mode, "model_name": model_name}

    def fanout(state: CheckState):
        keys = (
            "project_id", "llm_verdicts", "certs", "performances", "laws",
            "profile", "precheck_names", "deadline", "model_name",
            "company_material_names",
        )
        return [
            Send("judge", {"req": r, "state": {k: state[k] for k in keys if k in state}})
            for r in state["requirements"]
        ]

    def judge(payload: dict) -> dict:
        req = SimpleNamespace(**payload["req"])
        st = payload["state"]
        result = judge_one(req, st, st.get("llm_verdicts", {}), st.get("model_name", ""))
        project_id = st.get("project_id")
        if project_id is not None:
            progress.item_done(project_id, result["verdict"])
        return {"judged": [result]}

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
                    r["judge_path"] = JUDGE_PATH_HUMAN
                    r["reason"] = d.get("reason") or "人工裁决"
        return {"results": results, "interrupted": bool(pending) and state.get("require_confirmation", False)}

    def verify(state: CheckState) -> dict:
        """引用校验节点：逐条回查双侧证据（招标原文页码定位 + 企业材料定位）。"""
        progress.set_stage(state["project_id"], "verify")
        results, warned = verify_results(state["results"], state)
        return {"results": results, "verify_warnings": warned}

    def persist(state: CheckState) -> dict:
        progress.set_stage(state["project_id"], "persist")
        user = db.get(User, state["user_id"])
        summary = persist_results(
            db,
            state["project_id"],
            state["results"],
            state.get("mode", "rules"),
            user,
            model_name=state.get("model_name", ""),
        )
        return {"summary": summary}

    def signoff(state: CheckState) -> dict:
        """报告签发节点：require_signoff 时 interrupt，人工确认后固化报告快照。"""
        summary = state.get("summary") or {}
        if not state.get("require_signoff"):
            if not state.get("defer_finish") and summary:
                progress.finish(state["project_id"], summary)
            return {"signed": False}
        progress.set_stage(state["project_id"], "sign", "waiting_human")
        decision = interrupt(
            {
                "stage": "signoff",
                "message": "自查报告已生成，请确认后签发",
                "summary": summary,
            }
        )
        if not decision or decision.get("action") != "sign":
            if not state.get("defer_finish"):
                progress.finish(state["project_id"], summary)
            return {"signed": False}
        user = db.get(User, state["user_id"])
        # verify_warnings 由 sign_check_report 按当前落库结果统一统计（含保留的人工确认行）
        snapshot = sign_check_report(
            db,
            state["project_id"],
            user,
            note=str(decision.get("note") or ""),
            signed_by=str(decision.get("signed_by") or ""),
            model_name=state.get("model_name", ""),
        )
        if not state.get("defer_finish"):
            progress.finish(state["project_id"], summary)
        return {"signed": True, "report_version": snapshot["version"] if snapshot else None}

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


__all__ = ["build_check_graph", "checkpointer"]
