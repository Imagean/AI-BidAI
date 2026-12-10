"""MCP 工具生态测试：三 server 核心函数 + 注册表调用 + 审计落库。"""
import pytest


@pytest.fixture(scope="module")
def auth_headers(client):
    from tests.conftest import admin_login

    return admin_login(client)


def test_filesystem_server_tools(client, auth_headers):
    from app.mcp.filesystem_server import list_tender_files, read_text_file, search_text_files

    files = list_tender_files()
    assert "count" in files and isinstance(files["files"], list)

    # read_text_file 路径越界防护
    with pytest.raises(ValueError):
        read_text_file(rel_path="../../etc/passwd")
    with pytest.raises(FileNotFoundError):
        read_text_file(rel_path="not_exists.txt")

    hits = search_text_files(keyword="绝对不存在的关键词xyz")
    assert hits["count"] == 0


def test_mysql_server_tools(client, auth_headers):
    from app.mcp.mysql_server import latest_check_summary, project_stats, query_projects

    stats = project_stats()
    assert stats["projects"] >= 1  # pipeline fixture 建过项目
    assert "check_verdicts" in stats

    projects = query_projects(limit=5)
    assert projects["count"] >= 1

    summary = latest_check_summary()
    assert summary["project"] is not None and "summary" in summary

    summary2 = latest_check_summary(project_id=99999)
    assert summary2["summary"]["total"] == 0


def test_mock_credit_server_deterministic():
    from app.mcp.mock_credit_server import query_company_credit

    a = query_company_credit(company_name="华建集团")
    b = query_company_credit(company_name="华建集团")
    assert a == b  # 同名确定性
    assert 60 <= a["credit_score"] <= 100
    assert a["credit_grade"] in {"AAA", "AA", "A", "B"}
    with pytest.raises(ValueError):
        query_company_credit(company_name=" ")


def test_registry_call_tool_with_audit(client, auth_headers):
    """call_tool：结构化 trace + mcp_tool_log 审计落库 + 未注册工具容错。"""
    from app.db.session import SessionLocal
    from app.mcp import TOOL_REGISTRY, call_tool
    from app.models.bidding import McpToolLog

    assert len(TOOL_REGISTRY) == 7

    db = SessionLocal()
    try:
        before = db.query(McpToolLog).count()
        trace = call_tool(db, 1, "mysql.project_stats", {})
        assert trace["ok"] is True and trace["server"] == "mysql"
        assert trace["elapsed_ms"] >= 0 and trace["summary"]
        assert db.query(McpToolLog).count() == before + 1

        log = db.query(McpToolLog).order_by(McpToolLog.id.desc()).first()
        assert log.tool_name == "mysql.project_stats" and log.success

        # 未注册工具 → ok=False 且不落库成功记录
        bad = call_tool(db, 1, "nope.tool", {})
        assert bad["ok"] is False
    finally:
        db.close()


def test_mcp_servers_expose_tools():
    """三个 MCPServer 实例均注册了工具（stdio 独立运行可用性）。"""
    from app.mcp.filesystem_server import mcp as fs_mcp
    from app.mcp.mock_credit_server import mcp as credit_mcp
    from app.mcp.mysql_server import mcp as db_mcp

    import asyncio

    async def names(server):
        return [t.name for t in await server.list_tools()]

    fs_tools = asyncio.run(names(fs_mcp))
    db_tools = asyncio.run(names(db_mcp))
    credit_tools = asyncio.run(names(credit_mcp))
    assert len(fs_tools) == 3 and len(db_tools) == 3 and len(credit_tools) == 1
