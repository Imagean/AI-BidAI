"""归属标识解析与项目归属校验辅助（解析函数与迁移共享 bid_shared 同一实现）。"""
from fastapi import HTTPException, status
from sqlalchemy import false

from bid_shared.ids import parse_owner_id

__all__ = [
    "parse_owner_id",
    "same_owner",
    "filter_by_owner",
    "ensure_resource_owner",
    "ensure_project_access",
]


def same_owner(owner_a, owner_b) -> bool:
    """两个归属值是否指向同一有效用户；任一缺失/畸形返回 False（fail-closed）。"""
    a = parse_owner_id(owner_a)
    b = parse_owner_id(owner_b)
    return a is not None and b is not None and a == b


def filter_by_owner(query, owner_column, user):
    """非管理员按 owner_id 限定查询；管理员原样返回（项目归属查询统一入口）。

    非管理员 user.id 缺失或畸形时 fail-closed 返回空结果，绝不退化为 `owner_id IS NULL`
    而暴露无主项目/资产（与 ensure_resource_owner 的无主仅管理员口径一致）。
    """
    if bool(getattr(user, "is_admin", False)):
        return query
    owner_id = parse_owner_id(getattr(user, "id", None))
    if owner_id is None:
        return query.filter(false())
    return query.filter(owner_column == owner_id)


def ensure_resource_owner(resource, user, detail: str = "无权访问该资源") -> None:
    """校验用户可否访问带 owner_id 的资源：管理员放行；owner 为本人放行；无主或非本人→403。"""
    if bool(getattr(user, "is_admin", False)):
        return
    if not same_owner(getattr(resource, "owner_id", None), getattr(user, "id", None)):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


def ensure_project_access(project, user) -> None:
    """校验用户可否访问项目：管理员放行；owner_id 为本人放行；无主或非本人→403。"""
    ensure_resource_owner(project, user, detail="无权访问该项目")
