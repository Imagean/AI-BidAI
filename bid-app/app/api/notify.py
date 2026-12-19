"""站内通知中心（PRD F15）：节点提醒、AI 任务完成通知、到期预警。"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.core.ownership import filter_by_owner
from app.db.session import get_db
from app.models.tender import Notice
from app.models.user import User
from app.schemas.common import ApiResponse
router = APIRouter(prefix="/api/notices", tags=["notices"])


@router.get("", response_model=ApiResponse)
def list_notices(unread_only: bool = False, limit: int = 50, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    q = db.query(Notice).filter((Notice.user_id == user.id) | (Notice.user_id.is_(None)))
    if unread_only:
        q = q.filter(Notice.is_read.is_(False))
    rows = q.order_by(Notice.is_read.asc(), Notice.id.desc()).limit(limit).all()
    unread = (
        db.query(Notice)
        .filter((Notice.user_id == user.id) | (Notice.user_id.is_(None)), Notice.is_read.is_(False))
        .count()
    )
    return ApiResponse(
        data={
            "unread": unread,
            "items": [
                {"id": n.id, "title": n.title, "content": n.content, "level": n.level, "is_read": n.is_read, "created_at": n.created_at}
                for n in rows
            ],
        }
    )


class NoticePatch(BaseModel):
    is_read: bool = Field(default=True)


@router.patch("/read-all", response_model=ApiResponse)
def mark_all_read(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    updated = (
        db.query(Notice)
        .filter((Notice.user_id == user.id) | (Notice.user_id.is_(None)), Notice.is_read.is_(False))
        .update({"is_read": True}, synchronize_session=False)
    )
    db.commit()
    return ApiResponse(data={"updated": updated})


@router.patch("/{notice_id}", response_model=ApiResponse)
def mark_read(notice_id: int, body: NoticePatch, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    n = db.get(Notice, notice_id)
    if n is None or (n.user_id is not None and n.user_id != user.id):
        raise HTTPException(status_code=404, detail="通知不存在")
    n.is_read = body.is_read
    db.commit()
    return ApiResponse(data={"id": n.id, "is_read": n.is_read})


@router.post("/generate-reminders", response_model=ApiResponse)
def generate_reminders(days: int = 7, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """扫描 7 天内递交截止的项目，生成到期提醒（按标题去重，避免重复推送）。"""
    from datetime import date, timedelta

    from app.models.tender import TenderProject

    today = date.today()
    horizon = today + timedelta(days=days)
    q = db.query(TenderProject).filter(
        TenderProject.submit_deadline.isnot(None), TenderProject.submit_deadline >= today, TenderProject.submit_deadline <= horizon
    )
    # 归属隔离：普通用户仅扫描本人项目（无主项目不展示）
    projects = filter_by_owner(q, TenderProject.owner_id, user).all()
    created = 0
    for p in projects:
        title = f"递交截止提醒：{p.name}"
        if db.query(Notice).filter(Notice.title == title, Notice.user_id == user.id).first():
            continue
        left = (p.submit_deadline - today).days
        level = "danger" if left <= 2 else "warning" if left <= 5 else "info"
        db.add(Notice(user_id=user.id, title=title, content=f"距递交截止还有 {left} 天（{p.submit_deadline}）", level=level))
        created += 1
    db.commit()
    if created:
        from app.integrations.n8n import push_event_async_safe

        push_event_async_safe(
            db,
            "deadline.reminder",
            {
                "created": created,
                "items": [{"project_id": p.id, "name": p.name, "deadline": str(p.submit_deadline)} for p in projects],
            },
        )
    return ApiResponse(data={"created": created, "scanned": len(projects)})
