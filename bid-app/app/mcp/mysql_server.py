"""MCP server：mysql（投标台账只读查询，白名单查询集）。

独立运行：python -m app.mcp.mysql_server（stdio）
"""
from mcp.server.mcpserver import MCPServer
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.ownership import same_owner
from app.db.session import SessionLocal
from app.mcp.common import audited_call

mcp = MCPServer("bid-mysql", instructions="投标台账只读查询：项目清单、统计、自查汇总。禁止任何写操作。")


def _session(db: Session | None) -> Session:
    return db if db is not None else SessionLocal()


# ---------- 核心函数（供 registry 进程内直连与测试） ----------
def query_projects(db: Session | None = None, limit: int = 20, owner_id: int | None = None) -> dict:
    from app.models.tender import TenderProject

    session = _session(db)
    try:
        q = session.query(TenderProject)
        if owner_id is not None:  # Agent 调用时按归属隔离，防止跨租户读取
            q = q.filter(TenderProject.owner_id == owner_id)
        rows = q.order_by(TenderProject.id.desc()).limit(limit).all()
        return {
            "count": len(rows),
            "projects": [{"id": r.id, "name": r.name, "status": r.status, "created_at": str(r.created_at or "")} for r in rows],
        }
    finally:
        if db is None:
            session.close()


def project_stats(db: Session | None = None, owner_id: int | None = None) -> dict:
    from app.models.bidding import CheckResult, RequirementItem
    from app.models.tender import TenderProject

    session = _session(db)
    try:
        project_q = session.query(TenderProject.id)
        if owner_id is not None:
            project_q = project_q.filter(TenderProject.owner_id == owner_id)
        owned_ids = [pid for (pid,) in project_q.all()]
        req_q = session.query(func.count(RequirementItem.id))
        verdict_q = session.query(CheckResult.verdict, func.count(CheckResult.id)).group_by(CheckResult.verdict)
        if owner_id is not None:
            req_q = req_q.filter(RequirementItem.project_id.in_(owned_ids))
            verdict_q = verdict_q.filter(CheckResult.project_id.in_(owned_ids))
        return {
            "projects": len(owned_ids),
            "requirements": req_q.scalar() or 0,
            "check_verdicts": {v: c for v, c in verdict_q.all()},
        }
    finally:
        if db is None:
            session.close()


def latest_check_summary(db: Session | None = None, project_id: int = 0, owner_id: int | None = None) -> dict:
    from app.models.bidding import CheckResult
    from app.models.tender import TenderProject

    session = _session(db)
    try:
        if project_id:
            project = session.get(TenderProject, project_id)
            # 指定项目也须归属校验，防止直接查询他人项目汇总
            if (
                project is not None
                and owner_id is not None
                and not same_owner(project.owner_id, owner_id)
            ):
                project = None
        else:
            q = session.query(TenderProject)
            if owner_id is not None:
                q = q.filter(TenderProject.owner_id == owner_id)
            project = q.order_by(TenderProject.id.desc()).first()
        if project is None:
            return {"project": None, "summary": {"total": 0}}
        rows = session.query(CheckResult).filter(CheckResult.project_id == project.id).all()
        counter: dict[str, int] = {}
        for r in rows:
            counter[r.verdict] = counter.get(r.verdict, 0) + 1
        return {
            "project": {"id": project.id, "name": project.name},
            "summary": {"total": len(rows), **counter},
        }
    finally:
        if db is None:
            session.close()


# ---------- MCP tool 包装（归属隔离：显式 owner_id 或 MCP_OWNER_ID） ----------
@mcp.tool()
def tool_query_projects(limit: int = 20, owner_id: int | None = None) -> dict:
    """查询投标项目台账（最新 limit 条，按调用者归属隔离）。"""
    return audited_call(
        owner_id,
        "mysql",
        "mysql.query_projects",
        {"limit": limit},
        lambda owner: query_projects(limit=limit, owner_id=owner),
    )


@mcp.tool()
def tool_project_stats(owner_id: int | None = None) -> dict:
    """台账统计：项目数、要求条数、自查结论分布（按调用者归属隔离）。"""
    return audited_call(
        owner_id,
        "mysql",
        "mysql.project_stats",
        {},
        lambda owner: project_stats(owner_id=owner),
    )


@mcp.tool()
def tool_latest_check_summary(project_id: int = 0, owner_id: int | None = None) -> dict:
    """查询指定项目（默认最新项目）的符合性自查汇总（按调用者归属隔离）。"""
    return audited_call(
        owner_id,
        "mysql",
        "mysql.latest_check_summary",
        {"project_id": project_id},
        lambda owner: latest_check_summary(project_id=project_id, owner_id=owner),
    )


if __name__ == "__main__":
    mcp.run("stdio")
