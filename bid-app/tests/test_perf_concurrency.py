"""并发性能优化的行为回归测试：提速的同时不得破坏顺序、条数与归属隔离。"""
import json
from types import SimpleNamespace

from app.core import llm
from app.services import check, documents
from app.services.drafts import _asset_text_from_hits


def test_extract_batches_parallel_preserve_order(monkeypatch):
    """分批并行抽取：调用次数与条款顺序须与串行版一致。"""
    chunks = [
        SimpleNamespace(page_no=i + 1, content=f"要求{i}：须提供证明材料。" * 400)
        for i in range(6)
    ]
    monkeypatch.setattr(documents.settings, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(documents, "EXTRACT_BATCH_WORKERS", 3)
    calls = []

    def fake_chat(prompt, **kw):
        calls.append(prompt)
        head = [l for l in prompt.splitlines() if l.startswith("[P")][:1]
        return json.dumps([
            {"content": l, "clause_nature": "normal", "category": "tech", "judge_type": "boolean"}
            for l in head
        ], ensure_ascii=False)

    monkeypatch.setattr(llm, "llm_chat", fake_chat)
    out = documents._llm_extract_requirements(chunks)
    assert len(calls) == 6
    assert len(out) == 6
    assert [it["content"][:3] for it in out] == [f"要求{i}" for i in range(6)]


def test_check_verdicts_batched_parallel(monkeypatch):
    """批量判定拆批并行：所有 requirement_id 均得到结论，不丢项。"""
    reqs = [SimpleNamespace(id=i + 1, content=f"资格条款第{i}条：须具备相应资质证书") for i in range(30)]
    monkeypatch.setattr(check.settings, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(check, "LLM_CHECK_BATCH_SIZE", 10)
    monkeypatch.setattr(check, "LLM_CHECK_WORKERS", 3)
    calls = []

    def fake_chat(prompt, meta=None, **kw):
        calls.append(prompt)
        if isinstance(meta, dict):
            meta["model"] = "bench-model"
        lines = [l for l in prompt.splitlines() if ". " in l[:5] and l[:2].rstrip(".").isdigit()]
        return json.dumps([
            {"content": l.split(". ", 1)[1][:20], "verdict": "pass", "reason": "ok", "company_evidence": "证"}
            for l in lines
        ], ensure_ascii=False)

    monkeypatch.setattr(llm, "llm_chat", fake_chat)
    meta = {}
    out = check.llm_check_verdicts(reqs, [], [], [], meta=meta)
    assert len(calls) == 3
    assert set(out) == {r.id for r in reqs}
    assert meta["model"] == "bench-model"


def test_draft_asset_text_ownership_isolation():
    """历史应答命中后仍须受归属字典约束，并行化不得放宽隔离。"""
    allowed = {7: SimpleNamespace(id=7, won=True, title="A 中标应答", content="正文内容")}
    assert "A 中标应答" in _asset_text_from_hits([{"id": "asset-7"}], allowed)
    assert _asset_text_from_hits([{"id": "asset-99"}], allowed) == ""
    assert _asset_text_from_hits([{"id": "bad"}], allowed) == ""
