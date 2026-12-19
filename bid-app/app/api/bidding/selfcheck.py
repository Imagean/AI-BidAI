"""符合性自查路由：执行、人工裁决、报告与签发快照。"""

import logging

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.api.bidding._shared import new_router
from app.core.deps import get_current_user
from app.db.session import get_db
from app.models.bidding import CheckResult, RequirementItem
from app.models.user import User
from app.schemas.common import ApiResponse
from app.services import check_progress as progress
from app.services.check import JUDGE_PATH_HUMAN
from app.services.check_engine import (
    build_check_report,
    finalize_waiting_human_if_resolved,
    notify_check_done,
    refresh_result_after_human,
    run_check_fallback,
    sign_check_report as sign_check_report_snapshot,
)
from app.services.project_access import get_project

logger = logging.getLogger(__name__)

router = new_router()


# 判定逻辑位于 app.services.check（供路由与 LangGraph 流水线共用）


class CheckRunBody(BaseModel):
    require_confirmation: bool = False
    require_signoff: bool = False


@router.post("/projects/{project_id}/check/run", response_model=ApiResponse)
def run_check(
    project_id: int,
    body: CheckRunBody | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """LangGraph 流水线执行符合性自查；异常时回退同步规则引擎。"""
    get_project(db, project_id, user)
    if not db.query(RequirementItem).filter(RequirementItem.project_id == project_id).count():
        raise HTTPException(status_code=400, detail="该项目尚无抽取的要求，请先上传并解析招标文件")

    require_confirmation = bool(body and body.require_confirmation)
    require_signoff = bool(body and body.require_signoff)
    try:
        from app.graph.check_pipeline import (
            build_check_graph,
            clear_thread_interrupt,
            create_check_thread,
            mark_thread_interrupted,
        )

        graph = build_check_graph(db, user.id)
        thread_id = create_check_thread(project_id, user.id)
        result = graph.invoke(
            {
                "project_id": project_id,
                "user_id": user.id,
                "require_confirmation": require_confirmation,
                "require_signoff": require_signoff,
            },
            config={"configurable": {"thread_id": thread_id}},
        )
        if result.get("__interrupt__"):
            mark_thread_interrupted(thread_id)
            payload = result["__interrupt__"][0].value or {}
            if payload.get("pending_items"):
                return ApiResponse(
                    data={
                        "interrupted": True,
                        "stage": "confirm",
                        "mode": result.get("mode", "rules"),
                        "pending_items": payload["pending_items"],
                    }
                )
            return ApiResponse(data={"interrupted": True, "stage": "signoff", **payload})
        clear_thread_interrupt(thread_id)
        summary = result["summary"]
        notify_check_done(db, project_id, user.id, summary)
        return ApiResponse(data={**summary, "mode": result.get("mode", "rules")})
    except Exception as exc:  # noqa: BLE001 图执行失败回退同步引擎
        logger.warning(f"LangGraph 执行失败，回退同步引擎: {exc}")
        # 图执行若因 flush/commit 失败（如 IntegrityError）中断，session 停在 needs-rollback
        # 状态；不回滚就调用兜底会抛 PendingRollbackError，兜底链路形同虚设。
        try:
            db.rollback()
        except Exception:  # noqa: BLE001 回滚本身失败不阻断兜底
            logger.warning("回退前 db.rollback() 失败，继续尝试同步兜底")
        progress.fail(project_id, str(exc))
        data = run_check_fallback(db, project_id, user)
        notify_check_done(db, project_id, user.id, data)
        return ApiResponse(data=data)


class CheckResumeBody(BaseModel):
    decisions: dict = Field(default_factory=dict)


@router.post("/projects/{project_id}/check/resume", response_model=ApiResponse)
def resume_check(
    project_id: int,
    body: CheckResumeBody,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """人工裁决/签发后恢复被 interrupt 的自查图：decisions = {requirement_id: {verdict, reason}} 或 {"action":"sign"}。"""
    from langgraph.types import Command

    from app.graph.check_pipeline import build_check_graph, clear_thread_interrupt, get_thread

    get_project(db, project_id, user)  # 归属校验：禁止恢复/签发他人项目
    decisions = dict(body.decisions or {})
    # 签发确认人强制以本次恢复操作的用户为准，不接受请求体伪造他人身份
    if decisions.get("action") == "sign":
        decisions["signed_by"] = user.username
    try:
        thread_id = get_thread(project_id, user.id)
        graph = build_check_graph(db, user.id)
        result = graph.invoke(Command(resume=decisions), config={"configurable": {"thread_id": thread_id}})
    except KeyError:
        raise HTTPException(status_code=400, detail="无可恢复的自查会话，请重新运行 check/run")
    except Exception as exc:  # noqa: BLE001 checkpoint 丢失/图执行异常：避免 500
        raise HTTPException(status_code=400, detail=f"恢复自查失败：{exc}")
    if result.get("__interrupt__"):
        payload = result["__interrupt__"][0].value or {}
        if payload.get("pending_items"):
            return ApiResponse(data={"interrupted": True, "stage": "confirm", "pending_items": payload["pending_items"]})
        return ApiResponse(data={"interrupted": True, "stage": "signoff", **payload})
    clear_thread_interrupt(thread_id)
    if result.get("summary"):
        # 进度收口由图中 signoff 节点统一处理（defer_finish 由后台 handler 收口），此处仅通知
        notify_check_done(db, project_id, user.id, result["summary"])
    return ApiResponse(
        data={
            **(result.get("summary") or {}),
            "mode": result.get("mode", "rules"),
            "resumed": True,
            "signed": bool(result.get("signed")),
            "report_version": result.get("report_version"),
        }
    )


@router.get("/projects/{project_id}/check/pending", response_model=ApiResponse)
def check_pending(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """读取 interrupt 中待人工裁决的条目（用于关闭弹窗或刷新页面后继续处理）。"""
    get_project(db, project_id, user)
    try:
        from app.graph.check_pipeline import build_check_graph, get_thread

        graph = build_check_graph(db, user.id)
        snapshot = graph.get_state({"configurable": {"thread_id": get_thread(project_id, user.id)}})
        next_nodes = snapshot.next or ()
        if "signoff" in next_nodes:
            return ApiResponse(
                data={
                    "active": True,
                    "stage": "signoff",
                    "summary": snapshot.values.get("summary") or {},
                    "pending_items": [],
                }
            )
        if "confirm" not in next_nodes:
            return ApiResponse(data={"active": False, "pending_items": []})
        pending = [
            {
                "requirement_id": r.get("requirement_id"),
                "item_no": r.get("item_no", ""),
                "tender_quote": r.get("tender_quote", ""),
                "reason": r.get("reason", ""),
            }
            for r in (snapshot.values.get("judged") or [])
            if r.get("verdict") == "insufficient"
        ]
        return ApiResponse(data={"active": bool(pending), "stage": "confirm", "pending_items": pending})
    except Exception:  # noqa: BLE001 无中断/进程重启后状态失效
        return ApiResponse(data={"active": False, "pending_items": []})


@router.get("/projects/{project_id}/check/progress", response_model=ApiResponse)
def check_progress(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """自查流水线实时进度（前端轮询）。"""
    get_project(db, project_id, user)
    return ApiResponse(data=progress.snapshot(project_id))


@router.get("/projects/{project_id}/check/report", response_model=ApiResponse)
def check_report(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    get_project(db, project_id, user)
    return ApiResponse(data=build_check_report(db, project_id))


class CheckResultPatch(BaseModel):
    verdict: str = Field(pattern="^(pass|partial|fail|insufficient)$")


VERDICT_LABELS = {"pass": "符合", "partial": "部分符合", "fail": "不符合", "insufficient": "证据不足"}


@router.patch("/check/results/{result_id}", response_model=ApiResponse)
def patch_check_result(
    result_id: int,
    body: CheckResultPatch,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    result = db.get(CheckResult, result_id)
    if result is None:
        raise HTTPException(status_code=404, detail="检查结果不存在")
    get_project(db, result.project_id, user)  # 归属校验：结果必须属于当前用户项目
    result.verdict = body.verdict
    result.judge_path = JUDGE_PATH_HUMAN
    result.human_confirmed = True
    result.reason = f"人工裁决：{VERDICT_LABELS.get(body.verdict, body.verdict)}"
    refresh_result_after_human(db, result)
    db.commit()
    finalize_waiting_human_if_resolved(db, result.project_id)
    write_audit(db, user, "update", "check_result", f"人工裁决检查结果 {result_id} -> {body.verdict}")
    return ApiResponse(
        data={
            "id": result.id,
            "verdict": result.verdict,
            "human_confirmed": True,
            "reason": result.reason,
            "law_citation": result.law_citation,
        }
    )


class CheckSignIn(BaseModel):
    note: str = Field(default="", max_length=255)


@router.post("/projects/{project_id}/check/sign", response_model=ApiResponse)
def sign_check_report(
    project_id: int,
    body: CheckSignIn | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """人工确认签发自查报告（PRD F6）：固化逐条结论、引用与模型标识。"""
    get_project(db, project_id, user)
    snapshot = sign_check_report_snapshot(db, project_id, user, note=(body.note if body else ""))
    if snapshot is None:
        raise HTTPException(status_code=400, detail="暂无自查结果，请先运行 check/run")
    return ApiResponse(data=snapshot)
