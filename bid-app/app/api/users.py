"""用户管理（管理员）。"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.core.deps import get_current_user, require_admin
from app.core.security import hash_password
from app.db.session import get_db
from app.models.user import OperationLog, Role, User, UserRole
from app.schemas.common import ApiResponse, UserCreate, UserOut, UserUpdate

router = APIRouter(prefix="/api/users", tags=["users"])


def _to_out(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "email": user.email,
        "is_active": user.is_active,
        "roles": user.role_codes,
        "created_at": user.created_at,
    }


def _set_roles(db: Session, user: User, role_codes: list[str]):
    roles = db.query(Role).filter(Role.code.in_(role_codes)).all()
    if len(roles) != len(set(role_codes)):
        raise HTTPException(status_code=400, detail="包含无效角色")
    user.roles.clear()
    for r in roles:
        user.roles.append(UserRole(role_id=r.id))


@router.get("", response_model=ApiResponse)
def list_users(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    users = db.query(User).order_by(User.id).all()
    return ApiResponse(data=[_to_out(u) for u in users])


@router.post("", response_model=ApiResponse)
def create_user(
    body: UserCreate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if db.query(User).filter(User.username == body.username).first():
        raise HTTPException(status_code=400, detail="用户名已存在")
    user = User(
        username=body.username,
        password_hash=hash_password(body.password),
        display_name=body.display_name,
        email=body.email,
    )
    _set_roles(db, user, body.roles)
    db.add(user)
    db.commit()
    write_audit(db, admin, "create", "user", f"创建用户 {body.username}")
    return ApiResponse(data=_to_out(user))


@router.put("/{user_id}", response_model=ApiResponse)
def update_user(
    user_id: int,
    body: UserUpdate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    if body.display_name is not None:
        user.display_name = body.display_name
    if body.email is not None:
        user.email = body.email
    if body.is_active is not None:
        user.is_active = body.is_active
    if body.password:
        user.password_hash = hash_password(body.password)
    if body.roles is not None:
        _set_roles(db, user, body.roles)
    db.commit()
    write_audit(db, admin, "update", "user", f"更新用户 {user.username}")
    return ApiResponse(data=_to_out(user))


@router.get("/logs", response_model=ApiResponse)
def list_logs(
    page: int = 1,
    page_size: int = 20,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    total = db.query(OperationLog).count()
    logs = (
        db.query(OperationLog)
        .order_by(OperationLog.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return ApiResponse(
        data={
            "total": total,
            "items": [
                {
                    "id": lg.id,
                    "username": lg.username,
                    "action": lg.action,
                    "resource": lg.resource,
                    "detail": lg.detail,
                    "ip": lg.ip,
                    "created_at": lg.created_at,
                }
                for lg in logs
            ],
        }
    )
