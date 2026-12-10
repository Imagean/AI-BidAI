"""缺口补全测试：#1 引用校验已在 test_bidding；本文件覆盖 #2 澄清函 / #3 合规问答。"""
import pytest


@pytest.fixture(scope="module")
def auth_headers(client):
    from tests.conftest import admin_login

    return admin_login(client)


def test_clarification_draft_template(client, auth_headers):
    """澄清函：规则模板兜底（无 LLM），含标题/称谓/逐条问题/落款。"""
    resp = client.post("/api/projects", headers=auth_headers, json={"name": "澄清函测试项目"})
    pid = resp.json()["data"]["id"]

    resp = client.post(
        f"/api/projects/{pid}/clarification-draft",
        headers=auth_headers,
        json={"questions": ["工期要求前后不一致，请明确以哪一章为准", "保证金比例是否超过预算2%"], "extra_context": ""},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["mode"] == "template"
    assert "澄清问题函" in data["title"]
    assert "致招标人" in data["content"]
    assert "工期要求前后不一致" in data["content"]
    assert "投标人（盖章）" in data["content"]

    resp = client.post(f"/api/projects/{pid}/clarification-draft", headers=auth_headers, json={"questions": ["  "]})
    assert resp.status_code == 400


def test_law_qa_with_citations(client, auth_headers):
    """合规问答：命中导入法条，answer 含法规名引用。"""
    resp = client.post(
        "/api/laws/import",
        headers=auth_headers,
        json=[
            {"law_name": "招标投标法实施条例", "article_no": "第二十六条", "content": "投标保证金不得超过招标项目估算价的2%"},
            {"law_name": "招标投标法", "article_no": "第九条", "content": "招标人不得以不合理的条件限制或者排斥潜在投标人"},
        ],
    )
    assert resp.status_code == 200

    resp = client.post("/api/laws/qa", headers=auth_headers, json={"question": "投标保证金最多能收多少？"})
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["citations"], "应命中法条"
    assert any("保证金" in c["content"] for c in data["citations"])
    assert "保证金" in data["answer"]

    # 未命中场景
    resp = client.post("/api/laws/qa", headers=auth_headers, json={"question": "q"})
    assert resp.status_code == 200


def test_score_scenario_compare(client, auth_headers):
    """多方案对比：基于最新测算按 delta 调整，clamp 到 [0, 满分]，delta 计算正确。"""
    resp = client.post("/api/projects", headers=auth_headers, json={"name": "方案对比测试项目"})
    pid = resp.json()["data"]["id"]
    client.put(
        f"/api/projects/{pid}/score-model",
        headers=auth_headers,
        json={
            "name": "综合评分",
            "items": [
                {"item_name": "业绩数量", "max_score": 10, "score_type": "objective", "rule_json": '{"metric":"performance_count","threshold":3}'},
                {"item_name": "技术方案", "max_score": 20, "score_type": "subjective", "rule_json": "{}"},
            ],
        },
    )
    resp = client.post(f"/api/projects/{pid}/score-calc", headers=auth_headers)
    base_total = resp.json()["data"]["total_min"]  # 方案对比以保守区间下界为基准

    # 未测算前建方案 → 400
    resp = client.post("/api/projects", headers=auth_headers, json={"name": "方案对比-无测算"})
    pid2 = resp.json()["data"]["id"]
    resp = client.post(
        f"/api/projects/{pid2}/score-scenarios",
        headers=auth_headers,
        json={"name": "x", "adjustments": [{"item_name": "技术方案", "delta": 5}]},
    )
    assert resp.status_code == 400

    # 联合体策略：业绩 +5（3.33→8.33）、技术 -2（clamp）
    resp = client.post(
        f"/api/projects/{pid}/score-scenarios",
        headers=auth_headers,
        json={
            "name": "联合体策略",
            "adjustments": [{"item_name": "业绩数量", "delta": 5}, {"item_name": "技术方案", "delta": -50}],
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["name"] == "联合体策略"
    perf = next(d for d in data["detail"] if d["item_name"] == "业绩数量")
    tech = next(d for d in data["detail"] if d["item_name"] == "技术方案")
    assert tech["got"] == 0  # -50 clamp 到 0
    assert 0 <= perf["got"] <= perf["max_score"]  # 调整后不越界
    assert data["total"] == round(sum(d["got"] for d in data["detail"]), 2)
    assert data["delta"] == round(data["total"] - base_total, 2)

    resp = client.get(f"/api/projects/{pid}/score-scenarios", headers=auth_headers)
    assert resp.status_code == 200
    items = resp.json()["data"]["items"]
    assert len(items) >= 1 and items[0]["name"] == "联合体策略"


def test_agent_clarify_and_law_intents(client, auth_headers):
    """Agent：澄清函意图与合规咨询意图路由。"""
    resp = client.post("/api/agent/chat", headers=auth_headers, json={"message": "帮我生成澄清函"})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert "澄清函" in data["reply"] or "暂无" in data["reply"]

    resp = client.post("/api/agent/chat", headers=auth_headers, json={"message": "投标保证金比例过高合规吗？"})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert "law.search" in [t["tool"] for t in data["tools_used"]]

    # 默认能力说明含新能力
    resp = client.post("/api/agent/chat", headers=auth_headers, json={"message": "你好"})
    assert "合规咨询" in resp.json()["data"]["reply"]
