"""招标项目/公告/商机/日历 CRUD（W1 核心业务骨架）。"""
from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.core.deps import get_current_user
from app.core.ownership import filter_by_owner
from app.core.text import escape_like
from app.core.timeutil import ensure_utc, iso_utc, local_to_utc, utc_now
from app.db.session import get_db
from app.models.bidding import RequirementItem
from app.models.tender import Announcement, BidCalendar, Opportunity, TenderFile, TenderProject
from app.models.user import User
from app.schemas.common import ApiResponse
from app.services.project_access import get_project, owned_project_ids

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
    has_tender_doc: bool = False,
    has_requirements: bool = False,
    page: int = 1,
    page_size: int = 20,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    # 归属隔离：普通用户仅可见本人项目（无主项目不展示，与 get_project 口径一致）
    q = filter_by_owner(db.query(TenderProject), TenderProject.owner_id, user)
    if keyword:
        like = f"%{escape_like(keyword)}%"
        q = q.filter(or_(TenderProject.name.like(like, escape="\\"), TenderProject.tender_no.like(like, escape="\\")))
    if status:
        q = q.filter(TenderProject.status == status)
    if has_tender_doc:
        # 仅返回已上传招标文档（file_type=tender_doc）的项目，供自查等工作台选择器使用
        q = q.filter(
            TenderProject.id.in_(
                db.query(TenderFile.project_id).filter(TenderFile.file_type == "tender_doc")
            )
        )
    if has_requirements:
        # 仅返回已抽取到要求条目的项目：自查的本质是对要求逐条核查，
        # 有文档但零要求的项目选进去只会撞「尚无抽取的要求」，不应出现在自查选择器里。
        q = q.filter(
            TenderProject.id.in_(db.query(RequirementItem.project_id))
        )
    total = q.count()
    items = q.order_by(TenderProject.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
    ids = [p.id for p in items]
    file_counts: dict[int, int] = {}
    doc_counts: dict[int, int] = {}
    req_counts: dict[int, int] = {}
    if ids:
        file_counts = dict(
            db.query(TenderFile.project_id, func.count(TenderFile.id))
            .filter(TenderFile.project_id.in_(ids))
            .group_by(TenderFile.project_id)
            .all()
        )
        doc_counts = dict(
            db.query(TenderFile.project_id, func.count(TenderFile.id))
            .filter(TenderFile.project_id.in_(ids), TenderFile.file_type == "tender_doc")
            .group_by(TenderFile.project_id)
            .all()
        )
        req_counts = dict(
            db.query(RequirementItem.project_id, func.count(RequirementItem.id))
            .filter(RequirementItem.project_id.in_(ids))
            .group_by(RequirementItem.project_id)
            .all()
        )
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
                    "file_count": file_counts.get(p.id, 0),
                    "tender_doc_count": doc_counts.get(p.id, 0),
                    "requirement_count": req_counts.get(p.id, 0),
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
def read_project(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    p = get_project(db, project_id, user)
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
    p = get_project(db, project_id, user)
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
    p = get_project(db, project_id, user)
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
        q = q.filter(Announcement.title.like(f"%{escape_like(keyword)}%", escape="\\"))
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
    q = db.query(BidCalendar).filter(
        BidCalendar.event_time >= now, BidCalendar.event_time <= now + timedelta(days=upcoming_days)
    )
    owned_ids = owned_project_ids(db, user)
    if owned_ids is not None:
        q = q.filter(BidCalendar.project_id.in_(owned_ids))
    events = q.order_by(BidCalendar.event_time).all()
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
    get_project(db, body.project_id, user)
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
    if event.project_id is None:
        # 历史无主节点（project_id 为空）仅管理员可删除
        if not user.is_admin:
            raise HTTPException(status_code=403, detail="无权访问该项目")
    else:
        get_project(db, event.project_id, user)
    db.delete(event)
    db.commit()
    write_audit(db, user, "delete", "bid_calendar", f"删除日历节点 {event_id}")
    return ApiResponse(data={"id": event_id})
