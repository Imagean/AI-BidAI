"""MCP server：mock-credit-api（模拟信用中国企业核验）。

确定性 mock：同一企业名返回稳定结果（md5 派生），便于演示与测试可复现。
独立运行：python -m app.mcp.mock_credit_server（stdio）
"""
import hashlib

from mcp.server.mcpserver import MCPServer

from app.mcp.common import audited_call

mcp = MCPServer("mock-credit-api", instructions="模拟企业信用核验 API：输入企业名返回信用分/等级/风险项。")


def query_company_credit(db=None, company_name: str = "", owner_id: int | None = None) -> dict:
    # owner_id 仅为满足 registry.call_tool 的归属形参契约：征信是公开 mock 数据，不按租户隔离。
    # 声明该形参后，registry 的 fail-closed 检查可正常注入调用者身份并放行普通用户。
    name = company_name.strip()
    if not name:
        raise ValueError("company_name 不能为空")
    digest = hashlib.md5(name.encode("utf-8")).hexdigest()
    score = 60 + int(digest[:2], 16) % 41  # 60-100
    grade = "AAA" if score >= 90 else "AA" if score >= 80 else "A" if score >= 70 else "B"
    abnormal = int(digest[2:4], 16) % 100 < 15  # ~15% 经营异常
    lawsuits = int(digest[4:6], 16) % 8
    return {
        "company_name": name,
        "credit_score": score,
        "credit_grade": grade,
        "registered_capital_wan": 100 + int(digest[6:8], 16) * 7,
        "business_abnormal": abnormal,
        "lawsuit_count": lawsuits,
        "bid_restriction": abnormal or lawsuits >= 5,
        "source": "mock-credit-api（模拟数据，仅供演示）",
    }


@mcp.tool()
def tool_query_company_credit(company_name: str, owner_id: int | None = None) -> dict:
    """核验企业信用：返回信用分/等级/经营异常/涉诉/投标限制（强制调用者归属）。"""
    return audited_call(
        owner_id,
        "mock-credit-api",
        "mock-credit-api.query_company_credit",
        {"company_name": company_name},
        lambda _owner: query_company_credit(company_name=company_name),
    )


if __name__ == "__main__":
    mcp.run("stdio")
