"""任务队列接口（F19 工程化：异步任务 + 多 worker）。"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core.deps import get_current_user
from app.models.user import User
from app.schemas.common import ApiResponse
from app.tasks import queue
from app.tasks.handlers import HANDLERS

router = APIRouter(prefix="/api", tags=["tasks"])


class TaskIn(BaseModel):
    task_type: str = Field(min_length=1, max_length=64)
    payload: dict = Field(default_factory=dict)
    max_attempts: int = Field(default=3, ge=1, le=10)


class DraftTaskIn(BaseModel):
    new_version: bool = False
    model: str = Field(default="auto", pattern="^(auto|api|finetune|template)$")


@router.post("/jobs", response_model=ApiResponse)
def enqueue_task(body: TaskIn, user: User = Depends(get_current_user)):
    if body.task_type not in HANDLERS:
        raise HTTPException(status_code=400, detail=f"不支持的任务类型：{body.task_type}（可选：{sorted(HANDLERS)}）")
    return ApiResponse(data=queue.enqueue(body.task_type, body.payload, body.max_attempts))


@router.get("/jobs", response_model=ApiResponse)
def list_tasks(
    status: str = "",
    task_type: str = "",
    limit: int = 50,
    user: User = Depends(get_current_user),
):
    return ApiResponse(data=queue.list_jobs(status=status, task_type=task_type, limit=limit))


@router.get("/jobs/stats", response_model=ApiResponse)
def job_stats(user: User = Depends(get_current_user)):
    return ApiResponse(data=queue.stats())


@router.get("/jobs/{job_id}", response_model=ApiResponse)
def get_task(job_id: int, user: User = Depends(get_current_user)):
    job = queue.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return ApiResponse(data=job)


@router.post("/jobs/{job_id}/cancel", response_model=ApiResponse)
def cancel_task(job_id: int, user: User = Depends(get_current_user)):
    if not queue.cancel(job_id):
        raise HTTPException(status_code=400, detail="仅待执行任务可取消")
    return ApiResponse(data={"id": job_id, "status": "cancelled"})


@router.post("/jobs/{job_id}/retry", response_model=ApiResponse)
def retry_task(job_id: int, user: User = Depends(get_current_user)):
    if not queue.retry(job_id):
        raise HTTPException(status_code=400, detail="仅失败/已取消任务可重试")
    return ApiResponse(data={"id": job_id, "status": "pending"})


@router.post("/files/{file_id}/parse-async", response_model=ApiResponse)
def parse_file_async(file_id: int, user: User = Depends(get_current_user)):
    from app.db.session import SessionLocal
    from app.models.tender import TenderFile

    with SessionLocal() as db:
        if db.get(TenderFile, file_id) is None:
            raise HTTPException(status_code=404, detail="文件不存在")
    return ApiResponse(data=queue.enqueue("file_parse", {"file_id": file_id, "user_id": user.id}))


@router.post("/files/{file_id}/extract-async", response_model=ApiResponse)
def extract_requirements_async(file_id: int, user: User = Depends(get_current_user)):
    from app.db.session import SessionLocal
    from app.models.tender import TenderFile

    with SessionLocal() as db:
        if db.get(TenderFile, file_id) is None:
            raise HTTPException(status_code=404, detail="文件不存在")
    return ApiResponse(data=queue.enqueue("requirement_extract", {"file_id": file_id, "user_id": user.id}))


@router.post("/projects/{project_id}/drafts/generate-async", response_model=ApiResponse)
def generate_drafts_async(
    project_id: int,
    body: DraftTaskIn | None = None,
    user: User = Depends(get_current_user),
):
    from app.db.session import SessionLocal
    from app.models.tender import TenderProject

    with SessionLocal() as db:
        if db.get(TenderProject, project_id) is None:
            raise HTTPException(status_code=404, detail="项目不存在")
    payload = {
        "project_id": project_id,
        "user_id": user.id,
        "new_version": bool(body and body.new_version),
        "model": body.model if body else "auto",
    }
    return ApiResponse(data=queue.enqueue("draft_generate", payload))


@router.post("/projects/{project_id}/check/run-async", response_model=ApiResponse)
def run_check_async(project_id: int, user: User = Depends(get_current_user)):
    """提交后台自查任务，立即返回 job_id；进度仍通过 /check/progress 查看。"""
    from app.db.session import SessionLocal
    from app.models.bidding import RequirementItem
    from app.models.tender import TenderProject

    with SessionLocal() as db:
        project = db.get(TenderProject, project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="项目不存在")
        if not db.query(RequirementItem).filter(RequirementItem.project_id == project_id).count():
            raise HTTPException(status_code=400, detail="该项目尚无抽取的要求")
    job = queue.enqueue("check_run", {"project_id": project_id, "user_id": user.id})
    return ApiResponse(data=job)
