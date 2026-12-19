"""合规问答服务：法规侧 RAG 检索 + LLM 引用回答（API 路由与 Agent 共用）。"""
from sqlalchemy import or_

from app.core import llm
from app.core.config import get_settings
from app.core.text import escape_like
from app.models.bidding import LawDoc

settings = get_settings()


def answer_law_question(db, question: str) -> dict:
    """回答招投标合规问题，返回 {"answer": str, "citations": list}；无命中时给出提示文案。"""
    # 空白输入短路：避免 `%%` 模式命中全库、把无关法条当权威引用
    cleaned = (question or "").strip()
    if not cleaned:
        return {"answer": "请输入要咨询的合规问题。", "citations": []}

    from app.rag import query as rag_query

    try:
        hits = rag_query("law", cleaned, n=3, min_similarity=0.05) or []
    except Exception:  # noqa: BLE001 向量库不可用时回退 LIKE
        hits = []
    citations = []
    for h in hits:
        if not isinstance(h, dict):
            continue
        meta = h.get("metadata") or {}
        doc = str(h.get("document") or "")[:200]
        if not doc.strip():
            continue
        citations.append(
            {
                "law_name": str(meta.get("law_name") or ""),
                "article_no": str(meta.get("article_no") or ""),
                "content": doc,
            }
        )
    if not citations:  # 向量库不可用时回退 LIKE（转义通配符，防全表扫描/注入）
        kw = cleaned[:8]
        pattern = f"%{escape_like(kw)}%"
        rows = (
            db.query(LawDoc)
            .filter(
                or_(
                    LawDoc.content.like(pattern, escape="\\"),
                    LawDoc.law_name.like(pattern, escape="\\"),
                )
            )
            .limit(3)
            .all()
        )
        citations = [
            {"law_name": r.law_name, "article_no": r.article_no, "content": (r.content or "")[:200]}
            for r in rows
        ]

    if not citations:
        return {"answer": "法规库中未检索到与该问题相关的法条，请补充导入相关法规后重试。", "citations": []}

    if settings.LLM_API_KEY:
        law_block = "\n".join(f"- 《{c['law_name']}》{c['article_no']}：{c['content']}" for c in citations)
        prompt = (
            "你是招投标合规律师。仅依据【参考法条】回答用户问题，回答须引用法规名与条款号；"
            "参考法条不足以回答时明确说明。\n"
            f"【参考法条】\n{law_block}\n【问题】{cleaned}\n"
            "只输出回答正文（200字内）。"
        )
        try:
            answer = llm.llm_chat(prompt, timeout=60.0, scene="qa")
        except Exception:  # noqa: BLE001 LLM 异常回退规则答案
            answer = ""
        if answer and answer.strip():
            return {"answer": answer.strip()[:1000], "citations": citations}
    # 规则回退：拼接法条原文作为回答
    answer = "根据检索到的法条：\n" + "\n".join(
        f"《{c['law_name']}》{c['article_no']}：{c['content']}" for c in citations
    )
    return {"answer": answer, "citations": citations}
