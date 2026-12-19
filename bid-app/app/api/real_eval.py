"""真实招标评测标注入口（PRD F18：真实数据标注 → 评测）。

数据来源：data/real/tender_annotation_queue.jsonl 导入 real_eval_item 表。
本模块提供：分页标注、进度统计、评测集导出（未达标时明确提示缺多少）。
"""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.core.deps import get_current_user
from app.core.text import escape_like
from app.db.session import get_db
from app.models.bidding import RealEvalItem
from app.models.user import User
from app.schemas.common import ApiResponse

router = APIRouter(prefix="/api/real-eval", tags=["real-eval"])

VERDICTS = ("pass", "partial", "fail", "insufficient")
CATEGORIES = ("qualification", "performance", "finance", "tech", "score", "formal")
MIN_TOTAL = 100
MIN_PER_CATEGORY = 10


class AnnotationIn(BaseModel):
    expected: str | None = None
    materials: str | None = Field(default=None, max_length=4000)
    label_status: str | None = Field(default=None, pattern="^(pending|ai_draft|human)$")


def _to_dict(item: RealEvalItem) -> dict:
    return {
        "id": item.item_id,
        "category": item.category,
        "content": item.content,
        "section": item.section,
        "source_doc_id": item.source_doc_id,
        "source_title": item.source_title,
        "source_url": item.source_url,
        "tender_file": item.tender_file,
        "page_start": item.page_start,
        "page_end": item.page_end,
        "nature": item.nature,
        "expected": item.expected,
        "materials": item.materials,
        "label_status": item.label_status,
        "annotator": item.annotator,
        "updated_at": item.updated_at.isoformat() if item.updated_at else None,
    }


def _progress(db: Session) -> dict:
    total = db.query(func.count(RealEvalItem.id)).scalar() or 0
    labeled = (
        db.query(func.count(RealEvalItem.id))
        .filter(RealEvalItem.expected != "", RealEvalItem.label_status == "human")
        .scalar()
        or 0
    )
    ai_draft = (
        db.query(func.count(RealEvalItem.id))
        .filter(RealEvalItem.expected != "", RealEvalItem.label_status == "ai_draft")
        .scalar()
        or 0
    )
    by_category = []
    for cat in CATEGORIES:
        cat_total = db.query(func.count(RealEvalItem.id)).filter(RealEvalItem.category == cat).scalar() or 0
        cat_labeled = (
            db.query(func.count(RealEvalItem.id))
            .filter(
                RealEvalItem.category == cat,
                RealEvalItem.expected != "",
                RealEvalItem.label_status == "human",
            )
            .scalar()
            or 0
        )
        by_category.append({"category": cat, "total": cat_total, "labeled": cat_labeled})
    by_status = {
        status: db.query(func.count(RealEvalItem.id)).filter(RealEvalItem.label_status == status).scalar() or 0
        for status in ("pending", "ai_draft", "human")
    }
    return {
        "total": int(total),
        "labeled": int(labeled),
        "ai_draft": int(ai_draft),
        "progress": round(labeled / total, 4) if total else 0.0,
        "target_total": MIN_TOTAL,
        "target_per_category": MIN_PER_CATEGORY,
        "by_category": by_category,
        "by_status": by_status,
    }


@router.get("/items", response_model=ApiResponse)
def list_items(
    category: str = "",
    status: str = "",
    keyword: str = "",
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    q = db.query(RealEvalItem)
    if category:
        q = q.filter(RealEvalItem.category == category)
    if status == "pending":
        q = q.filter(RealEvalItem.expected == "")
    elif status == "labeled":
        q = q.filter(RealEvalItem.expected != "")
    elif status in ("ai_draft", "human"):
        q = q.filter(RealEvalItem.label_status == status)
    if keyword:
        like = f"%{escape_like(keyword.strip())}%"
        q = q.filter(
            or_(
                RealEvalItem.content.like(like, escape="\\"),
                RealEvalItem.source_title.like(like, escape="\\"),
            )
        )
    total = q.count()
    rows = q.order_by(RealEvalItem.item_id).offset((page - 1) * page_size).limit(page_size).all()
    return ApiResponse(
        data={
            "total": total,
            "page": page,
            "page_size": page_size,
            "items": [_to_dict(r) for r in rows],
            "progress": _progress(db),
        }
    )


@router.patch("/items/{item_id}", response_model=ApiResponse)
def annotate_item(
    item_id: str,
    body: AnnotationIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    item = db.query(RealEvalItem).filter(RealEvalItem.item_id == item_id).first()
    if item is None:
        raise HTTPException(status_code=404, detail="标注条目不存在")

    if body.materials is not None:
        item.materials = body.materials.strip()

    if body.expected is not None:
        expected = body.expected.strip()
        if expected and expected not in VERDICTS:
            raise HTTPException(status_code=400, detail=f"expected 只能是 {VERDICTS} 或空字符串")
        if expected in ("pass", "partial", "fail") and not item.materials:
            raise HTTPException(status_code=400, detail="判 pass/partial/fail 时必须填写企业资料面（materials）")
        item.expected = expected
        item.label_status = "pending" if not expected else (body.label_status or "human")

    if body.label_status is not None and body.expected is None:
        item.label_status = body.label_status
    item.annotator = user.username
    item.updated_at = datetime.now(timezone.utc)
    db.commit()
    write_audit(db, user, "update", "real_eval_item", f"标注真实评测条目 {item_id}（{item.expected or '未判定'}）")
    return ApiResponse(data=_to_dict(item))


@router.get("/progress", response_model=ApiResponse)
def progress(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return ApiResponse(data=_progress(db))


@router.get("/export", response_model=ApiResponse)
def export_eval(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """返回已标注条目（评测文件结构）并给出达标状态；不落盘，落盘由 scripts/build_real_eval.py 完成。"""
    rows = (
        db.query(RealEvalItem)
        .filter(RealEvalItem.expected != "", RealEvalItem.label_status == "human")
        .order_by(RealEvalItem.item_id)
        .all()
    )
    ai_draft = (
        db.query(func.count(RealEvalItem.id))
        .filter(RealEvalItem.expected != "", RealEvalItem.label_status == "ai_draft")
        .scalar()
        or 0
    )
    by_cat = {cat: sum(1 for r in rows if r.category == cat) for cat in CATEGORIES}
    missing = []
    if ai_draft:
        missing.append(f"{ai_draft} 条 AI 草稿待人工确认")
    if len(rows) < MIN_TOTAL:
        missing.append(f"总标注 {len(rows)}/{MIN_TOTAL}")
    for cat, count in by_cat.items():
        if count < MIN_PER_CATEGORY:
            missing.append(f"{cat} {count}/{MIN_PER_CATEGORY}")
    blocked = [
        r.item_id
        for r in rows
        if r.expected in ("pass", "partial", "fail") and not (r.materials or "").strip()
    ]
    if blocked:
        missing.append(f"{len(blocked)} 条 pass/partial/fail 缺 materials")
    items = [
        {
            "id": r.item_id,
            "category": r.category,
            "content": r.content,
            "materials": r.materials,
            "expected": r.expected,
            "key": r.item_id,
            "source": {
                "title": r.source_title,
                "url": r.source_url,
                "file": r.tender_file,
                "page_start": r.page_start,
                "page_end": r.page_end,
            },
        }
        for r in rows
        if r.expected in VERDICTS
    ]
    return ApiResponse(
        data={
            "ready": not missing,
            "labeled": len(items),
            "by_category": by_cat,
            "missing": missing,
            "items": items,
        }
    )
