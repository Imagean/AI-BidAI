"""边角项单元测试（纯函数，不走 HTTP/DB）。

覆盖：金额解析与区间分档（中标率看板）、Agent 指标聚合（工具成功率/任务完成率）、
引用校验的双侧状态（PDF 定位所依赖的数据口径）。
"""
from types import SimpleNamespace

import pytest

from app.services.agent_stats import aggregate_agent_stats as _aggregate_agent_stats
from app.core.money import amount_band as _amount_band
from app.core.money import parse_amount_wan as _amount_wan


# ---------- 中标率看板：金额解析 ----------
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("320万元", 320.0),
        ("1.2亿", 12000.0),
        ("0.5亿元", 5000.0),
        ("850,000元", 85.0),
        ("850，000元", 85.0),  # 中文逗号
        ("80万", 80.0),
        ("1000000元", 100.0),
        ("", None),
        ("面议", None),
    ],
)
def test_amount_wan_parse(text, expected):
    assert _amount_wan(text) == expected


# ---------- 中标率看板：金额区间分档（左闭右开） ----------
@pytest.mark.parametrize(
    ("wan", "band"),
    [
        (0, "100万以下"),
        (99.99, "100万以下"),
        (100, "100-500万"),
        (499.9, "100-500万"),
        (500, "500-1000万"),
        (999.99, "500-1000万"),
        (1000, "1000万以上"),
        (99999, "1000万以上"),
    ],
)
def test_amount_band_boundaries(wan, band):
    assert _amount_band(wan) == band


# ---------- Agent 指标聚合 ----------
def _log(tool: str, server: str, ok: bool, elapsed: int):
    return SimpleNamespace(tool_name=tool, server_name=server, success=ok, elapsed_ms=elapsed)


def _task(status: str):
    return SimpleNamespace(status=status)


def test_agent_stats_empty():
    data = _aggregate_agent_stats([], [])
    assert data == {
        "total_calls": 0,
        "success_rate": 0.0,
        "avg_latency_ms": 0.0,
        "by_tool": [],
        "tasks": {"total": 0, "done": 0, "completion_rate": 0.0},
    }


def test_agent_stats_mixed_success_and_latency():
    logs = [
        _log("mysql.project_stats", "mysql", True, 10),
        _log("mysql.project_stats", "mysql", False, 30),
        _log("mock-credit-api.query_company_credit", "mock-credit-api", True, 20),
    ]
    tasks = [_task("done"), _task("todo"), _task("done"), _task("doing")]

    data = _aggregate_agent_stats(logs, tasks)
    assert data["total_calls"] == 3
    assert data["success_rate"] == round(2 / 3, 4)
    assert data["avg_latency_ms"] == 20.0

    by_tool = {t["tool"]: t for t in data["by_tool"]}
    stats = by_tool["mysql.project_stats"]
    assert stats["server"] == "mysql"
    assert stats["calls"] == 2 and stats["ok"] == 1
    assert stats["success_rate"] == 0.5
    assert stats["avg_latency_ms"] == 20.0  # (10+30)/2
    assert by_tool["mock-credit-api.query_company_credit"]["success_rate"] == 1.0

    assert data["tasks"] == {"total": 4, "done": 2, "completion_rate": 0.5}


def test_agent_stats_sorted_by_calls_desc():
    logs = [
        _log("a.one", "a", True, 5),
        _log("b.two", "b", True, 5),
        _log("b.two", "b", True, 5),
        _log("c.three", "c", True, 5),
        _log("c.three", "c", True, 5),
    ]
    tools = _aggregate_agent_stats(logs, [])["by_tool"]
    assert [t["tool"] for t in tools] == ["b.two", "c.three", "a.one"]
    assert tools[0]["calls"] == 2


# ---------- 引用校验状态（PDF 定位依赖 source_page/file_id） ----------
def test_verify_citation_states():
    from app.services.check import verify_citation

    tender_text = "★投标人须具备一级资质"
    corpus = ["建筑业企业一级资质证书 一级"]
    row = verify_citation(
        {"verdict": "pass", "reason": "匹配", "tender_quote": "★投标人须具备一级资质", "company_evidence": "建筑业企业一级资质证书 一级"},
        tender_text,
        corpus,
    )
    assert row["verify"] == {"tender": "ok", "company": "ok"}
