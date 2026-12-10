"""认证接口：登录 / 我的信息 / 审计日志写入。"""
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.core.security import create_access_token, verify_password
from app.db.session import get_db
from app.models.user import OperationLog, User
from app.schemas.common import ApiResponse, LoginRequest, LoginResponse

router = APIRouter(prefix="/api/auth", tags=["auth"])


def write_audit(db: Session, user: User | None, action: str, resource: str, detail: str = "", ip: str = ""):
    db.add(
        OperationLog(
            user_id=user.id if user else None,
            username=user.username if user else "",
            action=action,
            resource=resource,
            detail=detail,
            ip=ip,
        )
    )
    db.commit()


@router.post("/login", response_model=ApiResponse)
def login(body: LoginRequest, request: Request, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.username == body.username).first()
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="账号已禁用")
    token = create_access_token(user.username, user.role_codes[0] if user.role_codes else "bidder")
    write_audit(db, user, "login", "auth", ip=request.client.host if request.client else "")
    return ApiResponse(
        data=LoginResponse(
            access_token=token,
            username=user.username,
            display_name=user.display_name or user.username,
            roles=user.role_codes,
        ).model_dump()
    )


@router.get("/me", response_model=ApiResponse)
def me(user: User = Depends(get_current_user)):
    return ApiResponse(
        data={
            "username": user.username,
            "display_name": user.display_name or user.username,
            "email": user.email,
            "roles": user.role_codes,
        }
    )
