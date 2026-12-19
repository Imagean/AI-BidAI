"""任务队列接口（F19 工程化：异步任务 + 多 worker）。"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.deps import get_current_user, require_admin
from app.core.ownership import same_owner
from app.db.session import get_db
from app.models.bidding import RequirementItem
from app.models.tender import TenderFile
from app.models.user import User
from app.services.project_access import get_project
from app.schemas.common import ApiResponse
from app.tasks import queue
from app.tasks.handlers import HANDLERS

router = APIRouter(prefix="/api", tags=["tasks"])


def _assert_file_owner(db, file_id: int, user: User):
    """按文件反查项目做归属校验，返回文件行（归属规则复用 get_project）。"""
    f = db.get(TenderFile, file_id)
    if f is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    get_project(db, f.project_id, user)
    return f


class TaskIn(BaseModel):
    task_type: str = Field(min_length=1, max_length=64)
    payload: dict = Field(default_factory=dict)
    max_attempts: int = Field(default=3, ge=1, le=10)


class DraftTaskIn(BaseModel):
    new_version: bool = False
    model: str = Field(default="auto", pattern="^(auto|api|finetune|template)$")


@router.post("/jobs", response_model=ApiResponse)
def enqueue_task(body: TaskIn, user: User = Depends(require_admin)):
    """管理端投递后台任务（docs/06 §3.6：队列管理接口仅管理员可用）。"""
    if body.task_type not in HANDLERS:
        raise HTTPException(status_code=400, detail=f"不支持的任务类型：{body.task_type}（可选：{sorted(HANDLERS)}）")
    # 归属由服务端按当前登录管理员固化，不信任 payload 内的 user_id（docs/05 §5.1）
    return ApiResponse(data=queue.enqueue(body.task_type, body.payload, body.max_attempts, owner_user_id=user.id))


@router.get("/jobs", response_model=ApiResponse)
def list_tasks(
    status: str = "",
    task_type: str = "",
    limit: int = 50,
    user: User = Depends(require_admin),
):
    return ApiResponse(data=queue.list_jobs(status=status, task_type=task_type, limit=limit))


@router.get("/jobs/stats", response_model=ApiResponse)
def job_stats(user: User = Depends(require_admin)):
    return ApiResponse(data=queue.stats())


@router.get("/jobs/{job_id}", response_model=ApiResponse)
def get_task(job_id: int, user: User = Depends(get_current_user)):
    """查询任务状态：管理员可查全部，普通用户仅可查自己提交的任务（前端轮询用）。"""
    job = queue.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    if not user.is_admin:
        # 授权只看服务端入队时固化的 owner_user_id，绝不信任 payload 里的 user_id；
        # 历史行（列为空）仅管理员可见（迁移已按 payload 回填归属）。
        if not same_owner(job.get("owner_user_id"), user.id):
            raise HTTPException(status_code=403, detail="无权查看该任务")
    return ApiResponse(data=job)


@router.post("/jobs/{job_id}/cancel", response_model=ApiResponse)
def cancel_task(job_id: int, user: User = Depends(require_admin)):
    if not queue.cancel(job_id):
        raise HTTPException(status_code=400, detail="仅待执行任务可取消")
    return ApiResponse(data={"id": job_id, "status": "cancelled"})


@router.post("/jobs/{job_id}/retry", response_model=ApiResponse)
def retry_task(job_id: int, user: User = Depends(require_admin)):
    if not queue.retry(job_id):
        raise HTTPException(status_code=400, detail="仅失败/已取消任务可重试")
    return ApiResponse(data={"id": job_id, "status": "pending"})


@router.post("/files/{file_id}/parse-async", response_model=ApiResponse)
def parse_file_async(
    file_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _assert_file_owner(db, file_id, user)
    return ApiResponse(data=queue.enqueue("file_parse", {"file_id": file_id, "user_id": user.id}, owner_user_id=user.id))


@router.post("/files/{file_id}/extract-async", response_model=ApiResponse)
def extract_requirements_async(
    file_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _assert_file_owner(db, file_id, user)
    return ApiResponse(data=queue.enqueue("requirement_extract", {"file_id": file_id, "user_id": user.id}, owner_user_id=user.id))


@router.post("/projects/{project_id}/drafts/generate-async", response_model=ApiResponse)
def generate_drafts_async(
    project_id: int,
    body: DraftTaskIn | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    get_project(db, project_id, user)
    payload = {
        "project_id": project_id,
        "user_id": user.id,
        "new_version": bool(body and body.new_version),
        "model": body.model if body else "auto",
    }
    return ApiResponse(data=queue.enqueue("draft_generate", payload, owner_user_id=user.id))


@router.post("/projects/{project_id}/check/run-async", response_model=ApiResponse)
def run_check_async(
    project_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """提交后台自查任务，立即返回 job_id；进度仍通过 /check/progress 查看。"""
    get_project(db, project_id, user)
    if not db.query(RequirementItem).filter(RequirementItem.project_id == project_id).count():
        raise HTTPException(status_code=400, detail="该项目尚无抽取的要求")
    job = queue.enqueue("check_run", {"project_id": project_id, "user_id": user.id}, owner_user_id=user.id)
    return ApiResponse(data=job)
