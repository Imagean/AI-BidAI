"""法规库、合规问答与澄清函草稿路由。"""

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.api.bidding._shared import new_router
from app.services.project_access import get_project
from app.core.deps import get_current_user, require_admin
from app.core.text import escape_like
from app.db.session import get_db
from app.models.bidding import LawDoc
from app.models.user import User
from app.schemas.common import ApiResponse
from app.services.clarify import clarify_draft
from app.services.law_qa import answer_law_question
from app.services.rag_sync import sync_law_row as _sync_law_row

router = new_router()


class LawIn(BaseModel):
    law_name: str = Field(min_length=1, max_length=255)
    article_no: str = Field(default="", max_length=32)
    content: str = Field(min_length=1)


@router.post("/laws/import", response_model=ApiResponse)
def import_laws(items: list[LawIn], user: User = Depends(require_admin), db: Session = Depends(get_db)):
    docs = []
    for item in items:
        law = LawDoc(**item.model_dump())
        db.add(law)
        docs.append(law)
    db.commit()
    for law in docs:  # 法规侧向量入库（失败静默）
        _sync_law_row(law.id, law.law_name, law.article_no, law.content)
    from app.services.check import clear_law_cache

    clear_law_cache()
    write_audit(db, user, "create", "law_doc", f"导入法规 {len(items)} 条")
    return ApiResponse(data={"imported": len(items)})


@router.get("/laws", response_model=ApiResponse)
def list_laws(q: str = "", user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    query = db.query(LawDoc)
    if q and q.strip():
        keyword = q.strip()[:50]
        like = f"%{escape_like(keyword)}%"
        query = query.filter(
            or_(
                LawDoc.law_name.like(like, escape="\\"),
                LawDoc.article_no.like(like, escape="\\"),
                LawDoc.content.like(like, escape="\\"),
            )
        )
    rows = query.order_by(LawDoc.id).all()
    return ApiResponse(
        data=[
            {"id": l.id, "law_name": l.law_name, "article_no": l.article_no, "content": l.content}
            for l in rows
        ]
    )


class LawQAIn(BaseModel):
    question: str = Field(min_length=1, max_length=500)


@router.post("/laws/qa", response_model=ApiResponse)
def law_qa(body: LawQAIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """法规侧 RAG 检索 + LLM 引用回答；无 LLM 时直接返回命中的法条原文。"""
    return ApiResponse(data=answer_law_question(db, body.question))


class ClarifyIn(BaseModel):
    questions: list[str] = Field(min_length=1, max_length=20)
    extra_context: str = Field(default="", max_length=1000)


@router.post("/projects/{project_id}/clarification-draft", response_model=ApiResponse)
def clarification_draft(
    project_id: int,
    body: ClarifyIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """生成澄清函草稿（参数校验在路由，草稿编排与 LLM 调用在 services.clarify）。"""
    project = get_project(db, project_id, user)
    questions = [q.strip() for q in body.questions if q.strip()]
    if not questions:
        raise HTTPException(status_code=400, detail="澄清问题不能为空")
    return ApiResponse(data=clarify_draft(project.name, questions, body.extra_context))
