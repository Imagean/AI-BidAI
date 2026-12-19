"""n8n 集成 API：状态、测试推送、周报推送与日志。"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.deps import get_current_user
from app.db.session import get_db
from app.integrations.n8n import build_weekly_report, push_event
from app.models.bidding import N8nWebhookLog
from app.models.user import User
from app.schemas.common import ApiResponse

router = APIRouter(prefix="/api/integrations/n8n", tags=["integrations"])
settings = get_settings()


@router.get("", response_model=ApiResponse)
def n8n_status(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    logs = db.query(N8nWebhookLog).order_by(N8nWebhookLog.id.desc()).limit(10).all()
    return ApiResponse(
        data={
            "configured": bool(settings.N8N_WEBHOOK_URL),
            "webhook_url": settings.N8N_WEBHOOK_URL,
            "events": ["parse.completed", "check.completed", "deadline.reminder", "weekly.report"],
            "recent_logs": [
                {
                    "id": r.id,
                    "event": r.event,
                    "status_code": r.status_code,
                    "success": r.success,
                    "elapsed_ms": r.elapsed_ms,
                    "response": r.response_summary,
                    "created_at": r.created_at,
                }
                for r in logs
            ],
        }
    )


@router.post("/test", response_model=ApiResponse)
def n8n_test(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """发送测试事件，验证 webhook 连通性。"""
    return ApiResponse(data=push_event(db, "test", {"message": "智标 BidAI 连通性测试", "operator": user.username}))


@router.post("/weekly-report", response_model=ApiResponse)
def n8n_weekly_report(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """生成并推送周报（项目/要求/自查/任务/未读通知/即将截止）。"""
    report = build_weekly_report(db, user)
    result = push_event(db, "weekly.report", report)
    return ApiResponse(data={"report": report, "push": result})
