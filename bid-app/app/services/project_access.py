"""项目访问归属校验（HTTP 路由与任务入口共用）。

统一口径：项目不存在→404；管理员放行；owner_id 为本人放行；
owner_id 为空（无主）或非本人→403（无主项目仅管理员可访问）。
"""
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.ownership import ensure_project_access, filter_by_owner
from app.models.tender import TenderProject
from app.models.user import User


def get_project(db: Session, project_id: int, user: User | None = None) -> TenderProject:
    """取项目并校验归属；不传 user 时仅校验存在性（供内部任务复用）。"""
    project = db.get(TenderProject, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    if user is not None:
        ensure_project_access(project, user)
    return project


def owned_project_ids(db: Session, user: User) -> list[int] | None:
    """用户拥有的项目 id 列表；管理员返回 None（表示不限范围）。"""
    if bool(getattr(user, "is_admin", False)):
        return None
    return [r[0] for r in filter_by_owner(db.query(TenderProject.id), TenderProject.owner_id, user).all()]
