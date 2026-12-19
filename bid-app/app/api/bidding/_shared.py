"""投标 API 各子模块共享设施：配置单例与统一 router 构造。

项目归属校验统一位于 app.services.project_access.get_project。
"""
from fastapi import APIRouter

from app.core.config import get_settings

settings = get_settings()


def new_router() -> APIRouter:
    """子模块统一 router（统一 tag；/api 前缀由包级聚合时添加）。"""
    return APIRouter(tags=["bidding"])
