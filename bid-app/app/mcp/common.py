"""MCP 工具公共辅助：归属解析与协议入口调用审计。"""
import json
import os
import time
from typing import Any, Callable

from app.core.config import get_settings
from app.core.ownership import parse_owner_id
from app.db.session import SessionLocal
from app.models.bidding import McpToolLog


def resolve_mcp_owner_id(owner_id: int | None) -> int:
    """MCP 工具归属：服务端 MCP_OWNER_ID（环境变量或 .env）优先于客户端 owner_id；缺失/畸形则拒绝。"""
    env_value = os.environ.get("MCP_OWNER_ID")
    if env_value is None:
        env_value = get_settings().MCP_OWNER_ID
    if env_value is not None and str(env_value).strip() != "":
        parsed = parse_owner_id(env_value)
        if parsed is None:
            raise ValueError("MCP_OWNER_ID 配置非法，无法确认调用者归属")
        return parsed
    parsed = parse_owner_id(owner_id)
    if parsed is None:
        raise ValueError("MCP 工具需通过 owner_id 参数或 MCP_OWNER_ID 环境变量指定调用者归属")
    return parsed


def _summarize(result: Any) -> str:
    if isinstance(result, dict):
        return json.dumps(result, ensure_ascii=False)[:120]
    return str(result)[:120]


def _write_log(
    user_id: int, server_name: str, tool_name: str, args: dict, summary: str, elapsed_ms: int, ok: bool
) -> None:
    try:
        with SessionLocal() as db:
            db.add(
                McpToolLog(
                    user_id=user_id,
                    server_name=server_name,
                    tool_name=tool_name,
                    args_json=json.dumps(args, ensure_ascii=False, default=str),
                    result_summary=summary[:500],
                    elapsed_ms=elapsed_ms,
                    success=ok,
                )
            )
            db.commit()
    except Exception:  # noqa: BLE001 审计失败不影响工具结果/异常语义
        pass


def run_audited_tool(owner_id: int, server_name: str, tool_name: str, args: dict, fn: Callable[[], Any]):
    """执行 MCP 协议工具并逐条写 mcp_tool_log（成功/失败均记，异常原样上抛）。"""
    started = time.perf_counter()
    ok = True
    summary = ""
    try:
        result = fn()
        summary = _summarize(result)
        return result
    except Exception as exc:  # noqa: BLE001 记录失败审计后上抛，保持工具原始语义
        ok = False
        summary = f"调用失败：{exc}"[:500]
        raise
    finally:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        _write_log(owner_id, server_name, tool_name, args, summary, elapsed_ms, ok)


def audited_call(owner_id: int | None, server_name: str, tool_name: str, args: dict, fn: Callable[[int], Any]):
    """协议入口统一包装：解析归属 → 执行 fn(owner) 并审计；归属缺失/非法也记失败审计后拒绝。"""
    try:
        owner = resolve_mcp_owner_id(owner_id)
    except ValueError as exc:
        _write_log(0, server_name, tool_name, args, f"拒绝调用：{exc}", 0, False)
        raise
    return run_audited_tool(owner, server_name, tool_name, args, lambda: fn(owner))
