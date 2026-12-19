"""项目任务与平台配置路由。"""

import json

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.api.bidding._shared import new_router
from app.core.deps import get_current_user, require_admin
from app.core.platform_config import DEFAULT_CONFIGS, get_config_value, list_configs
from app.db.session import get_db
from app.models.bidding import ProjectTask, SystemConfig
from app.models.user import User
from app.schemas.common import ApiResponse
from app.services.notices import push_notice
from app.services.project_access import get_project, owned_project_ids
from app.services.task_sync import sync_project_tasks as _sync_project_tasks

router = new_router()


@router.post("/projects/{pid}/tasks/generate", response_model=ApiResponse)
def tasks_generate(pid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    get_project(db, pid, user)
    data = _sync_project_tasks(db, pid)
    write_audit(
        db, user, "create", "project_task",
        f"项目 {pid} 同步任务：新增 {data['created']}、更新 {data['updated']}",
    )
    if data["created"]:
        push_notice(db, user.id, f"已生成 {data['created']} 条待办任务", f"项目 {pid} 根据进度自动生成待办，请到任务看板分配处理。", "info")
    return ApiResponse(data=data)


class TaskIn(BaseModel):
    project_id: int
    title: str = Field(min_length=1, max_length=255)
    assignee: str = Field(default="", max_length=64)


class TaskPatch(BaseModel):
    status: str | None = Field(default=None, pattern="^(todo|doing|done)$")
    assignee: str | None = Field(default=None, max_length=64)


@router.get("/tasks", response_model=ApiResponse)
def list_tasks(
    project_id: int | None = None,
    status: str = "",
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    q = db.query(ProjectTask)
    if project_id is not None:
        get_project(db, project_id, user)  # 归属校验（显式传 0 也校验，不再退化为宽范围）
        q = q.filter(ProjectTask.project_id == project_id)
    elif not user.is_admin:
        # 未指定项目时：普通用户仅可见自己拥有项目的任务（与 get_project 口径一致，无主项目不展示）
        q = q.filter(ProjectTask.project_id.in_(owned_project_ids(db, user) or []))
    if status:
        q = q.filter(ProjectTask.status == status)
    rows = q.order_by(ProjectTask.id.desc()).all()
    return ApiResponse(
        data=[
            {
                "id": t.id,
                "project_id": t.project_id,
                "title": t.title,
                "assignee": t.assignee,
                "status": t.status,
                "source": t.source,
                "manual_override": t.manual_override,
            }
            for t in rows
        ]
    )


@router.post("/tasks", response_model=ApiResponse)
def create_task(body: TaskIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    get_project(db, body.project_id, user)
    task = ProjectTask(project_id=body.project_id, title=body.title, assignee=body.assignee, status="todo", source="manual")
    db.add(task)
    db.commit()
    write_audit(db, user, "create", "project_task", f"新建任务：{body.title}")
    return ApiResponse(data={"id": task.id})


@router.patch("/tasks/{task_id}", response_model=ApiResponse)
def patch_task(task_id: int, body: TaskPatch, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    task = db.get(ProjectTask, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    get_project(db, task.project_id, user)  # 归属校验
    if body.status is not None:
        task.status = body.status
    if body.assignee is not None:
        task.assignee = body.assignee
    task.manual_override = True
    db.commit()
    write_audit(db, user, "update", "project_task", f"更新任务 {task_id}")
    return ApiResponse(data={"id": task.id, "status": task.status, "assignee": task.assignee})


class ConfigIn(BaseModel):
    value: object = None


@router.get("/config", response_model=ApiResponse)
def list_platform_configs(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """返回 F16 全部配置项（含默认值、生效值与是否自定义）。"""
    return ApiResponse(data=list_configs(db))


@router.get("/config/{key}", response_model=ApiResponse)
def get_config(key: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    spec = DEFAULT_CONFIGS.get(key)
    return ApiResponse(
        data={
            "key": key,
            "title": spec["title"] if spec else key,
            "value": get_config_value(db, key),
            "default_value": spec["value"] if spec else None,
        }
    )


@router.put("/config/{key}", response_model=ApiResponse)
def put_config(
    key: str,
    body: ConfigIn,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    spec = DEFAULT_CONFIGS.get(key)
    if spec is not None:
        expected = type(spec["value"])
        # bool 是 int 的子类：isinstance(True, int) 为 True，需显式排除以避免 bool 混入数值配置。
        type_ok = isinstance(body.value, expected) and not (
            expected in (int, float) and isinstance(body.value, bool)
        )
        if not type_ok:
            raise HTTPException(status_code=400, detail=f"配置 {key} 类型应为 {expected.__name__}")
    row = db.query(SystemConfig).filter(SystemConfig.key == key).first()
    value_json = json.dumps(body.value, ensure_ascii=False)
    if row is None:
        row = SystemConfig(key=key, value_json=value_json)
        db.add(row)
    else:
        row.value_json = value_json
    db.commit()
    write_audit(db, user, "update", "system_config", f"更新配置 {key}")
    return ApiResponse(data={"key": key, "value": get_config_value(db, key)})


@router.delete("/config/{key}", response_model=ApiResponse)
def reset_config(key: str, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    """恢复默认：删除自定义配置，回退内置默认值。"""
    db.query(SystemConfig).filter(SystemConfig.key == key).delete()
    db.commit()
    write_audit(db, user, "delete", "system_config", f"恢复默认配置 {key}")
    return ApiResponse(data={"key": key, "value": get_config_value(db, key), "is_custom": False})
