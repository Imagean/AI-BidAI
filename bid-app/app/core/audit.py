"""操作审计写入（API 与 services 共用，避免服务层反向依赖 API 层）。"""
from sqlalchemy.orm import Session

from app.models.user import OperationLog, User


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
