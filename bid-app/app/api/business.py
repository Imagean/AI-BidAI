"""招标项目/公告/商机/日历 CRUD（W1 核心业务骨架）。"""
from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.api.auth import write_audit
from app.core.deps import get_current_user
from app.core.timeutil import ensure_utc, iso_utc, local_to_utc, utc_now
from app.db.session import get_db
from app.models.tender import Announcement, BidCalendar, Opportunity, TenderFile, TenderProject
from app.models.user import User
from app.schemas.common import ApiResponse

router = APIRouter(prefix="/api", tags=["business"])


# ---------- 招标项目 ----------
class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    tender_no: str = Field(default="", max_length=128)
    tenderer: str = Field(default="", max_length=255)
    region: str = Field(default="", max_length=64)
    industry: str = Field(default="", max_length=64)
    budget: str = Field(default="", max_length=64)
    submit_deadline: date | None = None
    remark: str = Field(default="", max_length=2000)


class ProjectUpdate(BaseModel):
    name: str | None = None
    tender_no: str | None = None
    tenderer: str | None = None
    region: str | None = None
    industry: str | None = None
    budget: str | None = None
    status: str | None = None
    stage: str | None = None
    submit_deadline: date | None = None
    remark: str | None = None


@router.get("/projects", response_model=ApiResponse)
def list_projects(
    keyword: str = "",
    status: str = "",
    page: int = 1,
    page_size: int = 20,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    q = db.query(TenderProject)
    if keyword:
        like = f"%{keyword}%"
        q = q.filter(or_(TenderProject.name.like(like), TenderProject.tender_no.like(like)))
    if status:
        q = q.filter(TenderProject.status == status)
    total = q.count()
    items = q.order_by(TenderProject.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
    return ApiResponse(
        data={
            "total": total,
            "items": [
                {
                    "id": p.id,
                    "name": p.name,
                    "tender_no": p.tender_no,
                    "tenderer": p.tenderer,
                    "region": p.region,
                    "industry": p.industry,
                    "budget": p.budget,
                    "status": p.status,
                    "stage": p.stage,
                    "submit_deadline": p.submit_deadline,
                    "remark": p.remark,
                }
                for p in items
            ],
        }
    )


@router.post("/projects", response_model=ApiResponse)
def create_project(
    body: ProjectCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    project = TenderProject(**body.model_dump(), owner_id=user.id)
    db.add(project)
    db.commit()
    if body.submit_deadline:
        db.add(
            BidCalendar(
                project_id=project.id,
                event_type="submit",
                event_name=f"{body.name} 递交截止",
                event_time=local_to_utc(body.submit_deadline, time.max),
            )
        )
        db.commit()
    write_audit(db, user, "create", "tender_project", f"创建项目 {body.name}")
    return ApiResponse(data={"id": project.id})


@router.get("/projects/{project_id}", response_model=ApiResponse)
def get_project(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    p = db.query(TenderProject).filter(TenderProject.id == project_id).first()
    if p is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    files = db.query(TenderFile).filter(TenderFile.project_id == project_id).all()
    return ApiResponse(
        data={
            "id": p.id,
            "name": p.name,
            "tender_no": p.tender_no,
            "tenderer": p.tenderer,
            "region": p.region,
            "industry": p.industry,
            "budget": p.budget,
            "status": p.status,
            "stage": p.stage,
            "submit_deadline": p.submit_deadline,
            "open_time": p.open_time,
            "remark": p.remark,
            "files": [
                {
                    "id": f.id,
                    "file_type": f.file_type,
                    "file_name": f.file_name,
                    "parse_status": f.parse_status,
                    "version": f.version,
                }
                for f in files
            ],
        }
    )


@router.put("/projects/{project_id}", response_model=ApiResponse)
def update_project(
    project_id: int,
    body: ProjectUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    p = db.query(TenderProject).filter(TenderProject.id == project_id).first()
    if p is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    patch = body.model_dump(exclude_none=True)
    new_stage = patch.get("stage")
    if new_stage and new_stage != p.stage:
        # PRD F8：待递交/已递交必须经废标检查确认与递交门禁流转，禁止拖拽/直接改 stage 绕过
        if new_stage == "ready":
            raise HTTPException(status_code=400, detail="待递交须在自查页完成废标清单确认与递交前检查后流转")
        if new_stage == "submitted":
            if p.stage != "ready":
                raise HTTPException(status_code=400, detail="仅待递交项目可标记已递交，请先通过递交前检查")
            raise HTTPException(status_code=400, detail="已递交请在自查页通过「标记已递交」流转")
    for k, v in patch.items():
        setattr(p, k, v)
    db.commit()
    write_audit(db, user, "update", "tender_project", f"更新项目 {p.id}")
    return ApiResponse(data={"id": p.id})


@router.delete("/projects/{project_id}", response_model=ApiResponse)
def delete_project(
    project_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    p = db.query(TenderProject).filter(TenderProject.id == project_id).first()
    if p is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    p.status = "abandoned"
    db.commit()
    write_audit(db, user, "delete", "tender_project", f"废弃项目 {p.id}")
    return ApiResponse(data={"id": p.id})


# ---------- 公告与商机 ----------
@router.get("/announcements", response_model=ApiResponse)
def list_announcements(
    keyword: str = "",
    match_status: str = "",
    page: int = 1,
    page_size: int = 20,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    q = db.query(Announcement)
    if keyword:
        q = q.filter(Announcement.title.like(f"%{keyword}%"))
    if match_status:
        q = q.filter(Announcement.match_status == match_status)
    total = q.count()
    items = q.order_by(Announcement.match_score.desc(), Announcement.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
    opps = {}
    if items:
        opps = {
            o.announcement_id: o
            for o in db.query(Opportunity).filter(Opportunity.announcement_id.in_([a.id for a in items])).all()
        }
    return ApiResponse(
        data={
            "total": total,
            "items": [
                {
                    "id": a.id,
                    "title": a.title,
                    "source": a.source,
                    "region": a.region,
                    "industry": a.industry,
                    "budget": a.budget,
                    "publish_date": a.publish_date,
                    "deadline": a.deadline,
                    "match_status": a.match_status,
                    "match_score": a.match_score,
                    "match_reason": a.match_reason,
                    "source_url": a.source_url,
                    "opportunity_id": opps[a.id].id if a.id in opps else None,
                    "opportunity_status": opps[a.id].status if a.id in opps else "",
                    "abandon_reason": opps[a.id].abandon_reason if a.id in opps else "",
                }
                for a in items
            ],
        }
    )


class OpportunityPatch(BaseModel):
    status: str = Field(pattern="^(candidate|following|abandoned)$")
    abandon_reason: str = Field(default="", max_length=255)
    note: str | None = Field(default=None, max_length=2000)


@router.patch("/announcements/{announcement_id}/opportunity", response_model=ApiResponse)
def update_opportunity(
    announcement_id: int,
    body: OpportunityPatch,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """商机状态流转：候选/跟进/放弃（放弃必须记录原因）。"""
    announcement = db.query(Announcement).filter(Announcement.id == announcement_id).first()
    if announcement is None:
        raise HTTPException(status_code=404, detail="公告不存在")
    if body.status == "abandoned" and not body.abandon_reason.strip():
        raise HTTPException(status_code=400, detail="放弃商机必须填写放弃原因")
    opp = db.query(Opportunity).filter(Opportunity.announcement_id == announcement_id).first()
    if opp is None:
        opp = Opportunity(announcement_id=announcement_id, status="candidate")
        db.add(opp)
    opp.status = body.status
    opp.abandon_reason = body.abandon_reason.strip() if body.status == "abandoned" else ""
    if body.note is not None:
        opp.note = body.note
    if announcement.match_status != "matched":
        announcement.match_status = "dismissed" if body.status == "abandoned" else "candidate"
    db.commit()
    write_audit(db, user, "update", "opportunity", f"公告 {announcement_id} 商机状态改为 {body.status}")
    return ApiResponse(
        data={
            "id": opp.id,
            "announcement_id": announcement_id,
            "status": opp.status,
            "abandon_reason": opp.abandon_reason,
        }
    )


# ---------- 投标日历 ----------
@router.get("/calendar", response_model=ApiResponse)
def list_calendar(
    upcoming_days: int = 30,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    now = utc_now()
    events = (
        db.query(BidCalendar)
        .filter(BidCalendar.event_time >= now, BidCalendar.event_time <= now + timedelta(days=upcoming_days))
        .order_by(BidCalendar.event_time)
        .all()
    )
    return ApiResponse(
        data=[
            {
                "id": e.id,
                "project_id": e.project_id,
                "event_type": e.event_type,
                "event_name": e.event_name,
                "event_time": iso_utc(e.event_time),
            }
            for e in events
        ]
    )


class CalendarEventIn(BaseModel):
    project_id: int
    event_type: str = Field(default="custom", pattern="^(clarify|submit|open|custom)$")
    event_name: str = Field(min_length=1, max_length=255)
    event_time: datetime


@router.post("/calendar/events", response_model=ApiResponse)
def create_calendar_event(
    body: CalendarEventIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    project = db.get(TenderProject, body.project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    event = BidCalendar(
        project_id=body.project_id,
        event_type=body.event_type,
        event_name=body.event_name,
        event_time=ensure_utc(body.event_time),
    )
    db.add(event)
    db.commit()
    db.refresh(event)
    write_audit(db, user, "create", "bid_calendar", f"新增日历节点 {body.event_name}")
    return ApiResponse(data={"id": event.id})


@router.delete("/calendar/{event_id}", response_model=ApiResponse)
def delete_calendar_event(event_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    event = db.get(BidCalendar, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="日历节点不存在")
    db.delete(event)
    db.commit()
    write_audit(db, user, "delete", "bid_calendar", f"删除日历节点 {event_id}")
    return ApiResponse(data={"id": event_id})
