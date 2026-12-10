"""请求/响应模型。"""
from datetime import datetime

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=64)


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    username: str
    display_name: str
    roles: list[str]


class UserOut(BaseModel):
    id: int
    username: str
    display_name: str
    email: str
    is_active: bool
    roles: list[str]
    created_at: datetime


class UserCreate(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    password: str = Field(min_length=6, max_length=64)
    display_name: str = Field(default="", max_length=64)
    email: str = Field(default="", max_length=128)
    roles: list[str] = Field(default_factory=lambda: ["bidder"])


class UserUpdate(BaseModel):
    display_name: str | None = None
    email: str | None = None
    is_active: bool | None = None
    roles: list[str] | None = None
    password: str | None = Field(default=None, min_length=6, max_length=64)


class ApiResponse(BaseModel):
    code: int = 0
    message: str = "ok"
    data: object = None
