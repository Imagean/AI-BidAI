"""n8n 自动化集成（PRD 集成层 P2）。

事件：parse.completed / check.completed / deadline.reminder / weekly.report / test
配置 N8N_WEBHOOK_URL 后 POST JSON 到 webhook；每次推送记入 n8n_webhook_log。
未配置时静默返回 skipped（不影响主流程）。
"""
import json
import logging
import time
from datetime import date, timedelta

import httpx
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.bidding import CheckResult, N8nWebhookLog, ProjectTask, RequirementItem
from app.models.tender import Notice, TenderProject
from app.services.project_access import owned_project_ids

logger = logging.getLogger(__name__)
settings = get_settings()


def push_event(db: Session, event: str, payload: dict) -> dict:
    """推送事件到 n8n webhook，返回 {sent, status_code, elapsed_ms, reason}。永不抛异常。"""
    url = settings.N8N_WEBHOOK_URL
    if not url:
        return {"sent": False, "reason": "not_configured", "event": event}
    body = {"event": event, "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"), "data": payload}
    start = time.perf_counter()
    status_code, success, summary = 0, False, ""
    try:
        resp = httpx.post(url, json=body, timeout=10.0)
        status_code = resp.status_code
        success = resp.status_code < 400
        summary = (resp.text or "")[:200]
    except Exception as exc:  # noqa: BLE001 推送失败不影响主流程
        logger.warning(f"n8n webhook 推送失败（{event}）：{exc}")
        summary = str(exc)[:200]
    elapsed_ms = int((time.perf_counter() - start) * 1000)
    try:
        db.add(
            N8nWebhookLog(
                event=event,
                payload_json=json.dumps(body, ensure_ascii=False),
                status_code=status_code,
                success=success,
                response_summary=summary,
                elapsed_ms=elapsed_ms,
            )
        )
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
    return {"sent": True, "status_code": status_code, "success": success, "elapsed_ms": elapsed_ms, "event": event}


def push_event_async_safe(db: Session, event: str, payload: dict) -> None:
    """业务代码调用入口：吞掉所有异常。"""
    try:
        push_event(db, event, payload)
    except Exception:  # noqa: BLE001
        logger.warning(f"n8n 事件推送异常（{event}）", exc_info=True)


def build_weekly_report(db: Session, user) -> dict:
    """周报数据：近 7 天项目/要求/自查/任务/通知统计 + 即将截止项目。

    普通用户按项目 owner_id 隔离统计范围（管理员看全量），
    避免普通用户通过周报读取他人项目的数量、判定结果与截止信息。
    """
    today = date.today()
    week_ago = today - timedelta(days=7)
    horizon = today + timedelta(days=7)

    owned_ids = owned_project_ids(db, user)

    new_q = db.query(func.count(TenderProject.id)).filter(func.date(TenderProject.created_at) >= week_ago.isoformat())
    req_q = db.query(func.count(RequirementItem.id))
    verdict_q = db.query(CheckResult.verdict, func.count(CheckResult.id))
    task_q = db.query(func.count(ProjectTask.id)).filter(ProjectTask.status != "done")
    notice_q = db.query(func.count(Notice.id)).filter(Notice.is_read.is_(False))
    upcoming_q = db.query(TenderProject).filter(
        TenderProject.submit_deadline.isnot(None), TenderProject.submit_deadline >= today, TenderProject.submit_deadline <= horizon
    )
    if owned_ids is not None:
        new_q = new_q.filter(TenderProject.id.in_(owned_ids))
        req_q = req_q.filter(RequirementItem.project_id.in_(owned_ids))
        verdict_q = verdict_q.filter(CheckResult.project_id.in_(owned_ids))
        task_q = task_q.filter(ProjectTask.project_id.in_(owned_ids))
        notice_q = notice_q.filter(Notice.user_id == user.id)
        upcoming_q = upcoming_q.filter(TenderProject.id.in_(owned_ids))

    new_projects = new_q.scalar() or 0
    requirements = req_q.scalar() or 0
    verdicts = verdict_q.group_by(CheckResult.verdict).all()
    open_tasks = task_q.scalar() or 0
    unread_notices = notice_q.scalar() or 0
    upcoming = upcoming_q.all()
    return {
        "period": f"{(week_ago).isoformat()} ~ {today.isoformat()}",
        "new_projects": new_projects,
        "requirements_total": requirements,
        "check_verdicts": {v: c for v, c in verdicts},
        "open_tasks": open_tasks,
        "unread_notices": unread_notices,
        "upcoming_deadlines": [
            {"project_id": p.id, "name": p.name, "deadline": str(p.submit_deadline), "days_left": (p.submit_deadline - today).days}
            for p in upcoming[:20]
        ],
    }
