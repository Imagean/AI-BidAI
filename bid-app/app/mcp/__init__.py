"""MCP 工具生态（PRD 5.2）。

三个 MCP server（均可 `python -m app.mcp.<name>` 以 stdio 独立运行）：
- filesystem：招标/标书库文件只读访问
- mysql：投标台账只读查询（白名单 SQL）
- mock-credit-api：模拟信用中国企业核验

Agent 经 app.mcp.registry.call_tool 统一调用（进程内直连，等价 MCP client→server
的工具调用；每次调用记入 mcp_tool_log 审计表：工具名/参数/结果摘要/耗时）。
"""
from app.mcp.registry import TOOL_REGISTRY, call_tool

__all__ = ["TOOL_REGISTRY", "call_tool"]
