"""投标助手运行指标服务：基于 mcp_tool_log 与 project_task 聚合（评测中台真实数据源）。"""
from app.models.bidding import McpToolLog, ProjectTask
from app.services.project_access import owned_project_ids


def aggregate_agent_stats(logs: list, tasks: list) -> dict:
    """聚合 MCP 调用与任务数据（纯函数，便于单测）。logs 需有 success/tool_name/server_name/elapsed_ms。"""
    total = len(logs)
    ok_count = sum(1 for lg in logs if lg.success)
    by_tool: dict[str, dict] = {}
    for lg in logs:
        entry = by_tool.setdefault(
            lg.tool_name, {"tool": lg.tool_name, "server": lg.server_name, "calls": 0, "ok": 0, "elapsed_ms": 0}
        )
        entry["calls"] += 1
        entry["ok"] += 1 if lg.success else 0
        entry["elapsed_ms"] += lg.elapsed_ms
    tools = sorted(
        (
            {
                **{k: v for k, v in e.items() if k != "elapsed_ms"},
                "success_rate": round(e["ok"] / e["calls"], 4) if e["calls"] else 0.0,
                "avg_latency_ms": round(e["elapsed_ms"] / e["calls"], 1) if e["calls"] else 0.0,
            }
            for e in by_tool.values()
        ),
        key=lambda x: (-x["calls"], x["tool"]),
    )
    done = sum(1 for t in tasks if t.status == "done")
    return {
        "total_calls": total,
        "success_rate": round(ok_count / total, 4) if total else 0.0,
        "avg_latency_ms": round(sum(lg.elapsed_ms for lg in logs) / total, 1) if total else 0.0,
        "by_tool": tools,
        "tasks": {
            "total": len(tasks),
            "done": done,
            "completion_rate": round(done / len(tasks), 4) if tasks else 0.0,
        },
    }


def collect_agent_stats(db, user) -> dict:
    """按用户归属收集指标：普通用户仅统计自己的工具日志与项目任务，管理员统计全量。"""
    logs_q = db.query(McpToolLog)
    tasks_q = db.query(ProjectTask)
    if not user.is_admin:
        logs_q = logs_q.filter(McpToolLog.user_id == user.id)
        tasks_q = tasks_q.filter(ProjectTask.project_id.in_(owned_project_ids(db, user) or []))
    return aggregate_agent_stats(logs_q.all(), tasks_q.all())
