"""MCP 工具注册表：Agent 统一调用入口（进程内直连 + mcp_tool_log 审计）。

- TOOL_REGISTRY：注册全部可用工具（server.tool → 核心函数）
- call_tool：计时执行、结果摘要、审计落库，返回结构化 trace（工具名/参数/结果/耗时）
  供前端"工具调用链路可视化"（PRD F14）。
"""
import inspect
import json
import logging
import time
from typing import Any, Callable

from sqlalchemy.orm import Session

from app.core.ownership import parse_owner_id, same_owner
from app.mcp.filesystem_server import list_tender_files, read_text_file, search_text_files
from app.mcp.mock_credit_server import query_company_credit
from app.mcp.mysql_server import latest_check_summary, project_stats, query_projects
from app.models.bidding import McpToolLog
from app.models.tender import TenderProject
from app.models.user import User

logger = logging.getLogger(__name__)

TOOL_REGISTRY: dict[str, Callable[..., dict]] = {
    "filesystem.list_tender_files": list_tender_files,
    "filesystem.read_text_file": read_text_file,
    "filesystem.search_text_files": search_text_files,
    "mysql.query_projects": query_projects,
    "mysql.project_stats": project_stats,
    "mysql.latest_check_summary": latest_check_summary,
    "mock-credit-api.query_company_credit": query_company_credit,
}


def _is_admin(db: Session | None, user_id: int) -> bool:
    """调用者是否管理员（查不到用户按非管理员处理，保持最小权限）。"""
    if db is None:
        return False
    try:
        user = db.get(User, user_id)
        return bool(user is not None and getattr(user, "is_admin", False))
    except Exception:  # noqa: BLE001 查询失败按非管理员处理
        return False


def _project_owned(db: Session, user_id: int, project_id: Any) -> bool:
    """校验 project_id 是否属于调用者（管理员放行）。畸形值按无权处理。"""
    pid = parse_owner_id(project_id)
    if pid is None:
        return False
    project = db.get(TenderProject, pid) if db is not None else None
    return project is not None and (
        _is_admin(db, user_id) or same_owner(project.owner_id, user_id)
    )


def _summarize(result: Any) -> str:
    """结果摘要（进审计日志与前端 tooltip）。"""
    if isinstance(result, dict):
        for key in ("count", "projects", "summary", "credit_score"):
            if key in result:
                return f"{key}={result[key]}" if not isinstance(result[key], dict) else json.dumps(result[key], ensure_ascii=False)[:120]
        return json.dumps(result, ensure_ascii=False)[:120]
    return str(result)[:120]


def _log_tool_call(db: Session, user_id: int, trace: dict, args: dict) -> None:
    """工具调用统一落审计（成功/失败/未注册/越权均逐条写入 mcp_tool_log）。"""
    try:
        db.add(
            McpToolLog(
                user_id=user_id,
                server_name=trace["server"],
                tool_name=trace["tool"],
                args_json=json.dumps(args, ensure_ascii=False),
                result_summary=trace.get("summary", ""),
                elapsed_ms=int(trace.get("elapsed_ms", 0)),
                success=bool(trace.get("ok")),
            )
        )
        db.commit()
    except Exception:  # noqa: BLE001 审计失败不影响主流程
        db.rollback()


def call_tool(db: Session, user_id: int, tool_name: str, args: dict | None = None) -> dict:
    """调用注册表工具并记录审计。返回 {server, tool, args, ok, summary, elapsed_ms, ...}。"""
    args = args or {}
    fn = TOOL_REGISTRY.get(tool_name)
    trace: dict[str, Any] = {"server": tool_name.split(".", 1)[0], "tool": tool_name, "args": args}
    if fn is None:
        trace.update(ok=False, summary=f"未注册的工具：{tool_name}", elapsed_ms=0)
        _log_tool_call(db, user_id, trace, args)
        return trace
    # 租户守卫：普通用户显式传入具体 project_id 时，必须是其本人项目，否则拒绝执行。
    # project_id=0 表示“最新项目”语义，由工具内部按 owner_id 过滤，不做存在性校验。
    # 阻挡 LLM/提示注入用他人 project_id 套取数据；管理员放行。
    if "project_id" in args and not _is_admin(db, user_id):
        raw_pid = "" if args.get("project_id") is None else str(args.get("project_id")).strip()
        if raw_pid != "0" and not _project_owned(db, user_id, args["project_id"]):
            trace.update(ok=False, summary="无权访问该项目", elapsed_ms=0)
            _log_tool_call(db, user_id, trace, args)
            return trace
    start = time.perf_counter()
    ok, result, summary = True, None, ""
    try:
        # 归属参数（owner_id/user_id）只由服务端按认证身份注入，绝不信任调用方/LLM 传来的值。
        # 先无条件剥离，避免管理员会话被注入 owner_id=<他人> 时查询被 scope 到别的租户；
        # 工具声明了 owner_id 形参时：管理员不注入（None=看全部），普通用户强制限定为自己。
        call_args = {k: v for k, v in args.items() if k not in ("owner_id", "user_id")}
        try:
            params = set(inspect.signature(fn).parameters)
        except (TypeError, ValueError):  # 无法内省签名（如 C 扩展/动态包装）：按最小权限拒绝
            params = set()
        if not _is_admin(db, user_id):
            # fail-closed：普通用户调用必须能注入归属，否则该工具无法按租户限定，
            # 一律拒绝，避免 owner_id 被剥离后以 permissive 默认值越权读取全量。
            if "owner_id" not in params and "user_id" not in params:
                raise PermissionError("该工具不支持按调用者归属隔离，拒绝执行")
            if "owner_id" in params:
                call_args["owner_id"] = user_id
            else:
                call_args["user_id"] = user_id
        result = fn(db, **call_args)
        summary = _summarize(result)
        trace.update(ok=True, result=result)
    except Exception as exc:  # noqa: BLE001 工具失败不阻断 Agent，记录后返回错误 trace
        logger.warning(f"MCP 工具 {tool_name} 调用失败: {exc}")
        ok, summary = False, f"调用失败：{exc}"
    elapsed_ms = int((time.perf_counter() - start) * 1000)
    trace.update(ok=ok, summary=summary, elapsed_ms=elapsed_ms)
    _log_tool_call(db, user_id, trace, args)
    return trace
