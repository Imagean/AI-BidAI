"""站内通知生成统一入口（服务层，API 路由与自查编排共用）。"""
from sqlalchemy.orm import Session

from app.models.tender import Notice


def push_notice(db: Session, user_id: int | None, title: str, content: str = "", level: str = "info") -> None:
    """通知生成统一入口（业务事件处调用；失败不阻断主流程）。"""
    try:
        db.add(Notice(user_id=user_id, title=title, content=content, level=level))
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
