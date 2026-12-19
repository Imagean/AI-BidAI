"""Agent ReAct 循环：工具选择、最终回答与回退路径。"""
import json

import pytest


@pytest.fixture(scope="module")
def auth_headers(client):
    from tests.conftest import admin_login

    return admin_login(client)


def _admin_user():
    from app.db.session import SessionLocal
    from app.models.user import User

    with SessionLocal() as db:
        return db.query(User).first()


def test_react_loop_calls_tool_and_answers(client, monkeypatch):
    from app.core import llm as llm_core
    from app.services.agent_chat import agent_react_reply

    replies = iter(
        [
            json.dumps(
                {"thought": "先查询最近项目", "action": "mysql.query_projects", "args": {"limit": 2}},
                ensure_ascii=False,
            ),
            json.dumps(
                {"thought": "信息足够", "action": "final", "answer": "已查询到最近项目，可继续查看项目详情。"},
                ensure_ascii=False,
            ),
        ]
    )
    monkeypatch.setattr(llm_core, "llm_chat", lambda *args, **kwargs: next(replies))

    user = _admin_user()
    from app.db.session import SessionLocal

    with SessionLocal() as db:
        reply, traces, steps = agent_react_reply("最近有什么项目？", user, db)

    assert "项目" in reply
    assert len(traces) == 1
    assert traces[0]["tool"] == "mysql.query_projects"
    assert steps[-1]["action"] == "final"


def test_react_invalid_output_returns_none(client, monkeypatch):
    from app.core import llm as llm_core
    from app.services.agent_chat import agent_react_reply

    monkeypatch.setattr(llm_core, "llm_chat", lambda *args, **kwargs: "抱歉，我无法回答")

    user = _admin_user()
    from app.db.session import SessionLocal

    with SessionLocal() as db:
        assert agent_react_reply("随便问问", user, db) is None


def test_agent_endpoint_falls_back_without_llm(client, auth_headers):
    resp = client.post(
        "/api/agent/chat",
        headers=auth_headers,
        json={"message": "最近有什么项目？", "mode": "react"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["reply"]
    assert "tools_used" in data
