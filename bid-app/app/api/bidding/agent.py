"""投标助手 Agent 路由（附件上传、对话入口、运行指标）。

业务编排与持久化逻辑见 app.services.agent_chat / agent_attachments / agent_stats，
路由层仅做参数校验与响应组装。
"""
from fastapi import Depends, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.bidding._shared import new_router
from app.core.deps import get_current_user
from app.db.session import get_db
from app.models.user import User
from app.schemas.common import ApiResponse
from app.services.agent_attachments import AttachmentUploadError, handle_agent_upload
from app.services.agent_chat import agent_chat_reply
from app.services.agent_stats import collect_agent_stats

router = new_router()


class AgentChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    mode: str = Field(default="auto", pattern="^(auto|router|react)$")
    attachment_id: str = Field(default="", max_length=64)


@router.post("/agent/upload", response_model=ApiResponse)
def agent_upload(file: UploadFile, user: User = Depends(get_current_user)):
    """投标助手附件上传：解析文本后供后续对话引用。"""
    try:
        data = handle_agent_upload(file, user.id)
    except AttachmentUploadError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return ApiResponse(data=data)


@router.post("/agent/chat", response_model=ApiResponse)
def agent_chat(body: AgentChatIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """auto：有 LLM 时走 ReAct，失败回退意图路由；router 强制规则路由。"""
    return ApiResponse(data=agent_chat_reply(body.message, body.mode, body.attachment_id, user, db))


@router.get("/agent/stats", response_model=ApiResponse)
def agent_stats(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """基于 mcp_tool_log 与 project_task 的运行指标（评测中台真实数据源）。"""
    return ApiResponse(data=collect_agent_stats(db, user))
