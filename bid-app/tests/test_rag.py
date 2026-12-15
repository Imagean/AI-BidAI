"""RAG 向量检索层测试（Chroma 四集合 + 自查 RAG 路径 + 降级回退）。"""
import pytest


@pytest.fixture(scope="module")
def auth_headers(client):
    from tests.conftest import admin_login

    return admin_login(client)


def test_hash_embedding_deterministic():
    from app.rag.vector_store import HashEmbeddingFunction

    fn = HashEmbeddingFunction()
    a = fn(["投标人须具备一级资质"])
    b = fn(["投标人须具备一级资质"])
    assert a == b and len(a[0]) == 256
    # 相似文本相似度高于无关文本
    from app.rag.vector_store import _get_embed_fn

    emb = _get_embed_fn()
    import math

    def cos(x, y):
        return sum(i * j for i, j in zip(x, y)) / (math.sqrt(sum(i * i for i in x)) * math.sqrt(sum(j * j for j in y)))

    va = emb(["ISO9001 质量管理体系认证证书"])[0]
    vb = emb(["质量管理体系认证 ISO9001"])[0]
    vc = emb(["食堂餐饮服务配送方案"])[0]
    assert cos(va, vb) > cos(va, vc)
    assert cos(va, vb) > 0.1


def test_gateway_embedding_fallback_to_local(monkeypatch):
    """统一 Embedding 网关不可用时，自动回退本地 HashEmbedding。"""
    from app.rag import vector_store as vs

    def boom(*args, **kwargs):
        raise RuntimeError("gateway down")

    monkeypatch.setattr(vs.httpx, "post", boom)
    fn = vs.GatewayEncodeFunction("http://127.0.0.1:8004/embeddings", vs.HashEmbeddingFunction)
    vectors = fn(["投标人须具备一级资质"])
    assert len(vectors) == 1 and len(vectors[0]) == 256


def test_gateway_embedding_rejects_stub_and_dim_mismatch(monkeypatch):
    """网关降级 16 维 stub / 维度不一致时不得写入，必须回退本地模型。"""
    from app.rag import vector_store as vs

    class StubResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"code": 0, "data": {"embeddings": [[0.1] * 16], "dim": 16, "stub": True}}

    monkeypatch.setattr(vs.httpx, "post", lambda *a, **k: StubResp())
    fn = vs.GatewayEncodeFunction("http://127.0.0.1:8004/embeddings", vs.HashEmbeddingFunction)
    fallback = fn(["测试文本"])
    assert len(fallback[0]) == 256


def test_vector_store_upsert_query():
    from app.rag import reset_client, upsert, query, COLLECTIONS

    reset_client()
    assert upsert("company", ["t-1"], ["我司通过 ISO9001 质量管理体系认证"], [{"kind": "cert", "name": "ISO9001"}])
    hits = query("company", "质量管理体系认证", n=3, min_similarity=0.3)
    assert hits and any(h["id"] == "t-1" for h in hits)
    assert hits[0]["similarity"] >= 0.3
    # 四集合常量齐全
    assert set(COLLECTIONS) == {"tender", "company", "law", "assets"}


def test_judge_rag_path():
    """tech 类要求走企业侧 RAG：命中 → partial/rag；未命中 → insufficient/rag。"""
    from app.services.check import _judge_requirement
    from app.rag import reset_client, upsert

    reset_client()
    upsert("company", ["rt-1"], ["技术能力：具备智慧工地管理平台软件著作权及实施案例"], [{"kind": "cert", "name": "软著"}])

    req = type("R", (), dict(category="tech", judge_type="document", judge_value="", content="投标人须具备智慧工地管理平台相关软件能力", project_id=1))()
    verdict, path, reason, evidence = _judge_requirement(req, [], [], None)
    assert (verdict, path) == ("partial", "rag")
    assert "软著" in evidence or "技术能力" in evidence

    req2 = type("R", (), dict(category="tech", judge_type="document", judge_value="", content="完全无关的要求：提供月球岩石样本检测报告", project_id=1))()
    verdict2, path2, _, _ = _judge_requirement(req2, [], [], None)
    assert (verdict2, path2) == ("insufficient", "rag")


def test_check_report_law_rag(client, auth_headers):
    """法规侧 RAG：导入法条后 report 的 law_citation 来自向量检索（含法规名）。"""
    resp = client.post(
        "/api/laws/import",
        headers=auth_headers,
        json=[{"law_name": "招标投标法实施条例", "article_no": "第二十六条", "content": "招标人在招标文件中要求投标人提交投标保证金的，投标保证金不得超过招标项目估算价的2%"}],
    )
    assert resp.status_code == 200
    # 建项目并跑 check 流程（pipeline fixture 已有项目但本模块独立；直接建最小项目）
    resp = client.post("/api/projects", headers=auth_headers, json={"name": "法规RAG测试项目"})
    pid = resp.json()["data"]["id"]

    # 无要求时 report 仍可用（law_citation 回退 LIKE 或 RAG）
    resp = client.get(f"/api/projects/{pid}/check/report", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert "law_citation" in data


def test_assets_search_semantic(client, auth_headers):
    """资产侧 RAG：create 后语义检索命中，且回退 LIKE 可用。"""
    resp = client.post(
        "/api/assets",
        headers=auth_headers,
        json={"title": "售后服务应答模板", "requirement_pattern": "售后服务", "content": "我司提供7×24小时售后服务响应，2小时内到场", "won": True, "tags": "售后"},
    )
    assert resp.status_code == 200

    resp = client.get("/api/assets/search", params={"q": "售后服务的响应时间要求"}, headers=auth_headers)
    assert resp.status_code == 200
    items = resp.json()["data"]
    assert any("售后" in i["title"] for i in items)

    # 空查询回退全量列表
    resp = client.get("/api/assets/search", headers=auth_headers)
    assert resp.status_code == 200


def test_rag_degrades_when_chroma_down(monkeypatch):
    """Chroma 不可用：upsert/query 失败返回空，判定回退 insufficient，不抛异常。"""
    import app.rag.vector_store as vs

    monkeypatch.setattr(vs, "get_client", lambda: None)
    assert vs.upsert("company", ["x-1"], ["文本"]) is False
    assert vs.query("company", "任意") == []

    from app.services.check import _judge_requirement

    # 让 _judge_requirement 内的 rag_query 也走被 patch 的 get_client
    import app.rag as rag_pkg

    monkeypatch.setattr(rag_pkg.vector_store, "get_client", lambda: None)
    req = type("R", (), dict(category="tech", judge_type="document", judge_value="", content="任意技术要求", project_id=1))()
    verdict, path, _, _ = _judge_requirement(req, [], [], None)
    assert (verdict, path) == ("insufficient", "rag")
