"""MCP server：mysql（投标台账只读查询，白名单查询集）。

独立运行：python -m app.mcp.mysql_server（stdio）
"""
from mcp.server.mcpserver import MCPServer
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.db.session import SessionLocal

mcp = MCPServer("bid-mysql", instructions="投标台账只读查询：项目清单、统计、自查汇总。禁止任何写操作。")


def _session(db: Session | None) -> Session:
    return db if db is not None else SessionLocal()


# ---------- 核心函数（供 registry 进程内直连与测试） ----------
def query_projects(db: Session | None = None, limit: int = 20) -> dict:
    from app.models.tender import TenderProject

    session = _session(db)
    try:
        rows = session.query(TenderProject).order_by(TenderProject.id.desc()).limit(limit).all()
        return {
            "count": len(rows),
            "projects": [{"id": r.id, "name": r.name, "status": r.status, "created_at": str(r.created_at or "")} for r in rows],
        }
    finally:
        if db is None:
            session.close()


def project_stats(db: Session | None = None) -> dict:
    from app.models.bidding import CheckResult, RequirementItem
    from app.models.tender import TenderProject

    session = _session(db)
    try:
        projects = session.query(func.count(TenderProject.id)).scalar() or 0
        requirements = session.query(func.count(RequirementItem.id)).scalar() or 0
        verdict_rows = session.query(CheckResult.verdict, func.count(CheckResult.id)).group_by(CheckResult.verdict).all()
        return {
            "projects": projects,
            "requirements": requirements,
            "check_verdicts": {v: c for v, c in verdict_rows},
        }
    finally:
        if db is None:
            session.close()


def latest_check_summary(db: Session | None = None, project_id: int = 0) -> dict:
    from app.models.bidding import CheckResult
    from app.models.tender import TenderProject

    session = _session(db)
    try:
        if not project_id:
            latest = session.query(TenderProject).order_by(TenderProject.id.desc()).first()
            if latest is None:
                return {"project": None, "summary": {}}
            project_id = latest.id
        project = session.get(TenderProject, project_id)
        rows = session.query(CheckResult).filter(CheckResult.project_id == project_id).all()
        counter: dict[str, int] = {}
        for r in rows:
            counter[r.verdict] = counter.get(r.verdict, 0) + 1
        return {
            "project": {"id": project_id, "name": project.name if project else ""},
            "summary": {"total": len(rows), **counter},
        }
    finally:
        if db is None:
            session.close()


# ---------- MCP tool 包装 ----------
@mcp.tool()
def tool_query_projects(limit: int = 20) -> dict:
    """查询投标项目台账（最新 limit 条）。"""
    return query_projects(limit=limit)


@mcp.tool()
def tool_project_stats() -> dict:
    """台账统计：项目数、要求条数、自查结论分布。"""
    return project_stats()


@mcp.tool()
def tool_latest_check_summary(project_id: int = 0) -> dict:
    """查询指定项目（默认最新项目）的符合性自查汇总。"""
    return latest_check_summary(project_id=project_id)


if __name__ == "__main__":
    mcp.run("stdio")
