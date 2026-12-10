"""MCP 工具注册表：Agent 统一调用入口（进程内直连 + mcp_tool_log 审计）。

- TOOL_REGISTRY：注册全部可用工具（server.tool → 核心函数）
- call_tool：计时执行、结果摘要、审计落库，返回结构化 trace（工具名/参数/结果/耗时）
  供前端"工具调用链路可视化"（PRD F14）。
"""
import json
import logging
import time
from typing import Any, Callable

from sqlalchemy.orm import Session

from app.models.bidding import McpToolLog

logger = logging.getLogger(__name__)

from app.mcp.filesystem_server import list_tender_files, read_text_file, search_text_files
from app.mcp.mock_credit_server import query_company_credit
from app.mcp.mysql_server import latest_check_summary, project_stats, query_projects

TOOL_REGISTRY: dict[str, Callable[..., dict]] = {
    "filesystem.list_tender_files": list_tender_files,
    "filesystem.read_text_file": read_text_file,
    "filesystem.search_text_files": search_text_files,
    "mysql.query_projects": query_projects,
    "mysql.project_stats": project_stats,
    "mysql.latest_check_summary": latest_check_summary,
    "mock-credit-api.query_company_credit": query_company_credit,
}


def _summarize(result: Any) -> str:
    """结果摘要（进审计日志与前端 tooltip）。"""
    if isinstance(result, dict):
        for key in ("count", "projects", "summary", "credit_score"):
            if key in result:
                return f"{key}={result[key]}" if not isinstance(result[key], dict) else json.dumps(result[key], ensure_ascii=False)[:120]
        return json.dumps(result, ensure_ascii=False)[:120]
    return str(result)[:120]


def call_tool(db: Session, user_id: int, tool_name: str, args: dict | None = None) -> dict:
    """调用注册表工具并记录审计。返回 {server, tool, args, ok, summary, elapsed_ms, ...}。"""
    args = args or {}
    fn = TOOL_REGISTRY.get(tool_name)
    trace: dict[str, Any] = {"server": tool_name.split(".", 1)[0], "tool": tool_name, "args": args}
    if fn is None:
        trace.update(ok=False, summary=f"未注册的工具：{tool_name}", elapsed_ms=0)
        return trace
    start = time.perf_counter()
    ok, result, summary = True, None, ""
    try:
        result = fn(db, **args)
        summary = _summarize(result)
        trace.update(ok=True, result=result)
    except Exception as exc:  # noqa: BLE001 工具失败不阻断 Agent，记录后返回错误 trace
        logger.warning(f"MCP 工具 {tool_name} 调用失败: {exc}")
        ok, summary = False, f"调用失败：{exc}"
    elapsed_ms = int((time.perf_counter() - start) * 1000)
    trace.update(ok=ok, summary=summary, elapsed_ms=elapsed_ms)
    try:
        db.add(
            McpToolLog(
                user_id=user_id,
                server_name=trace["server"],
                tool_name=tool_name,
                args_json=json.dumps(args, ensure_ascii=False),
                result_summary=summary,
                elapsed_ms=elapsed_ms,
                success=ok,
            )
        )
        db.commit()
    except Exception:  # noqa: BLE001 审计失败不影响主流程
        db.rollback()
    return trace
