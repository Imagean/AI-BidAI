"""LLM 网关调用与模型 JSON 输出解析（跨模块共用）。"""
import json
import logging
from typing import Any

import httpx

from app.core.config import get_settings

logger = logging.getLogger(__name__)

# 复用 HTTP 连接池：避免每次 LLM 调用都重建 TCP/TLS 连接（并发抽取/自查/草稿时收益显著）
# 线程安全；max_connections 与并发批次上限匹配，保留连接 30 秒。
_HTTP_CLIENT = httpx.Client(
    limits=httpx.Limits(max_connections=32, max_keepalive_connections=16, keepalive_expiry=30.0),
)


def llm_chat(
    prompt: str,
    timeout: float = 60.0,
    scene: str = "default",
    provider: str = "",
    meta: dict | None = None,
) -> str | None:
    """调用 model-gateway 的 LLM 能力；scene 决定 F19 场景路由，provider 可覆盖 api/local。

    - 配置 LLM_API_KEY 或显式指定本地 provider=local 时启用（本地微调模型不依赖云端密钥）；
    - meta 传入 dict 时回填实际模型标识与是否 stub，便于版本记录生成模型（PRD §11）。
    """
    settings = get_settings()
    if not settings.LLM_API_KEY and provider != "local":
        return None
    payload: dict[str, Any] = {"messages": [{"role": "user", "content": prompt}], "scene": scene}
    if provider:
        payload["provider"] = provider
    try:
        headers = {"X-API-Key": settings.GATEWAY_API_KEY} if settings.GATEWAY_API_KEY else None
        resp = _HTTP_CLIENT.post(settings.LLM_GATEWAY_URL, json=payload, headers=headers, timeout=timeout)
        resp.raise_for_status()
        result = resp.json()
        data = result.get("data") or {}
        if isinstance(meta, dict):
            meta["model"] = str(data.get("model") or "")
            meta["stub"] = bool(data.get("stub"))
        return data.get("content") or None
    except Exception:  # noqa: BLE001 静默回退规则引擎
        logger.warning("LLM gateway 调用失败，回退规则引擎")
        return None


def _json_slice(text: str, left: str, right: str) -> str | None:
    start, end = text.find(left), text.rfind(right)
    if start < 0 or end <= start:
        return None
    return text[start : end + 1]


def parse_llm_array(text: str | None) -> list | None:
    """从 LLM 输出中截取并解析 JSON 数组；失败返回 None。"""
    if not text:
        return None
    raw = _json_slice(str(text), "[", "]")
    if raw is None:
        return None
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return value if isinstance(value, list) else None


def parse_llm_object(text: str | None) -> dict | None:
    """从 LLM 输出中截取并解析 JSON 对象；失败返回 None。"""
    if not text:
        return None
    raw = _json_slice(str(text), "{", "}")
    if raw is None:
        return None
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return value if isinstance(value, dict) else None
