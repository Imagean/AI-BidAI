"""历史标书资产与中标率路由。"""

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.api.bidding._shared import new_router
from app.core.deps import get_current_user
from app.core.money import AMOUNT_BAND_LABELS, amount_band
from app.core.ownership import ensure_resource_owner, filter_by_owner
from app.core.text import escape_like
from app.db.session import get_db
from app.models.bidding import AnswerAsset, AnswerAssetMeta
from app.models.user import User
from app.schemas.common import ApiResponse
from app.services.rag_sync import sync_asset_row as _sync_asset_row

router = new_router()


ASSET_META_FIELDS = ("industry", "amount_wan", "qualification", "strategy")


class AssetIn(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    requirement_pattern: str = Field(default="", max_length=2000)
    content: str = Field(min_length=1)
    won: bool = False
    tags: str = Field(default="", max_length=255)
    industry: str = Field(default="", max_length=64)
    amount_wan: float = Field(default=0, ge=0)
    qualification: str = Field(default="", max_length=128)
    strategy: str = Field(default="", max_length=64)


class AssetPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    requirement_pattern: str | None = Field(default=None, max_length=2000)
    content: str | None = Field(default=None, min_length=1)
    won: bool | None = None
    tags: str | None = Field(default=None, max_length=255)
    industry: str | None = Field(default=None, max_length=64)
    amount_wan: float | None = Field(default=None, ge=0)
    qualification: str | None = Field(default=None, max_length=128)
    strategy: str | None = Field(default=None, max_length=64)


def _asset_meta_map(db: Session, asset_ids: set[int] | None = None) -> dict[int, AnswerAssetMeta]:
    """资产归因维度映射；传入 asset_ids 时仅返回指定资产的 meta，避免跨租户反推。"""
    query = db.query(AnswerAssetMeta)
    if asset_ids is not None:
        query = query.filter(AnswerAssetMeta.asset_id.in_(asset_ids))
    return {m.asset_id: m for m in query.all()}


def _get_owned_asset(db: Session, asset_id: int, user: User) -> AnswerAsset:
    """按归属取资产：管理员可取任意；普通用户仅可取自己的（含无主资产 fail-closed）。"""
    asset = db.get(AnswerAsset, asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="应答资产不存在")
    ensure_resource_owner(asset, user, detail="无权访问该应答资产")
    return asset


def _asset_payload(asset: AnswerAsset, meta: AnswerAssetMeta | None) -> dict:
    return {
        "id": asset.id,
        "title": asset.title,
        "requirement_pattern": asset.requirement_pattern,
        "content": asset.content,
        "won": asset.won,
        "tags": asset.tags,
        "industry": meta.industry if meta else "",
        "amount_wan": meta.amount_wan if meta else 0,
        "qualification": meta.qualification if meta else "",
        "strategy": meta.strategy if meta else "",
        "created_at": asset.created_at.isoformat() if asset.created_at else None,
    }


def _winrate_rows(assets: list[AnswerAsset], metas: dict[int, AnswerAssetMeta], key_fn) -> list[dict]:
    groups: dict[str, dict] = {}
    for asset in assets:
        meta = metas.get(asset.id)
        key = key_fn(asset, meta)
        if not key:
            continue
        group = groups.setdefault(key, {"key": key, "total": 0, "won": 0, "amount_wan": 0.0})
        group["total"] += 1
        group["won"] += 1 if asset.won else 0
        group["amount_wan"] += float(meta.amount_wan or 0) if meta else 0.0
    rows = list(groups.values())
    for row in rows:
        row["win_rate"] = round(row["won"] / row["total"], 4) if row["total"] else 0
        row["amount_wan"] = round(row["amount_wan"], 2)
    return rows


@router.get("/assets", response_model=ApiResponse)
def list_assets(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = filter_by_owner(db.query(AnswerAsset), AnswerAsset.owner_id, user).order_by(AnswerAsset.id.desc()).all()
    metas = _asset_meta_map(db, {a.id for a in rows})
    return ApiResponse(data=[_asset_payload(a, metas.get(a.id)) for a in rows])


@router.get("/assets/winrate", response_model=ApiResponse)
def asset_winrate(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """中标率看板：按行业/金额区间/资质类型/应答策略关联中标结果。"""
    assets = filter_by_owner(db.query(AnswerAsset), AnswerAsset.owner_id, user).all()
    metas = _asset_meta_map(db, {a.id for a in assets})
    won = sum(1 for a in assets if a.won)
    labeled = sum(1 for a in assets if a.id in metas)
    amounts = [m.amount_wan for m in metas.values() if m.amount_wan and m.amount_wan > 0]
    by_industry = _winrate_rows(assets, metas, lambda a, m: m.industry if m else "")
    by_qualification = _winrate_rows(assets, metas, lambda a, m: m.qualification if m else "")
    by_strategy = _winrate_rows(assets, metas, lambda a, m: m.strategy if m else "")
    by_amount_band = _winrate_rows(assets, metas, lambda a, m: amount_band(m.amount_wan) if m else "")
    band_order = {band: idx for idx, band in enumerate(AMOUNT_BAND_LABELS)}
    by_amount_band.sort(key=lambda r: band_order.get(r["key"], 99))
    for rows in (by_industry, by_qualification, by_strategy):
        rows.sort(key=lambda r: (-r["total"], -r["win_rate"]))
    return ApiResponse(
        data={
            "total": len(assets),
            "won": won,
            "win_rate": round(won / len(assets), 4) if assets else 0,
            "labeled": labeled,
            "avg_amount_wan": round(sum(amounts) / len(amounts), 2) if amounts else 0,
            "by_industry": by_industry,
            "by_amount_band": by_amount_band,
            "by_qualification": by_qualification,
            "by_strategy": by_strategy,
        }
    )


@router.post("/assets", response_model=ApiResponse)
def create_asset(body: AssetIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    payload = body.model_dump()
    meta_payload = {field: payload.pop(field) for field in ASSET_META_FIELDS}
    payload["owner_id"] = user.id
    asset = AnswerAsset(**payload)
    db.add(asset)
    db.flush()
    db.add(AnswerAssetMeta(asset_id=asset.id, **meta_payload))
    db.commit()
    _sync_asset_row(asset.id, asset.title, asset.content, asset.won)
    write_audit(db, user, "create", "answer_asset", f"新增应答资产 {body.title}")
    return ApiResponse(data={"id": asset.id})


@router.patch("/assets/{asset_id}", response_model=ApiResponse)
def update_asset(
    asset_id: int,
    body: AssetPatch,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    asset = _get_owned_asset(db, asset_id, user)
    patch = body.model_dump(exclude_unset=True)
    asset_fields = {"title", "requirement_pattern", "content", "won", "tags"}
    for field in asset_fields:
        if field in patch:
            setattr(asset, field, patch[field])
    meta = db.query(AnswerAssetMeta).filter(AnswerAssetMeta.asset_id == asset_id).first()
    if meta is None:
        meta = AnswerAssetMeta(asset_id=asset_id)
        db.add(meta)
    for field in ASSET_META_FIELDS:
        if field in patch:
            setattr(meta, field, patch[field])
    db.commit()
    _sync_asset_row(asset.id, asset.title, asset.content, asset.won)
    write_audit(db, user, "update", "answer_asset", f"更新应答资产 {asset.title}（won={asset.won}）")
    return ApiResponse(data=_asset_payload(asset, meta))


@router.delete("/assets/{asset_id}", response_model=ApiResponse)
def delete_asset(asset_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    asset = _get_owned_asset(db, asset_id, user)
    db.query(AnswerAssetMeta).filter(AnswerAssetMeta.asset_id == asset_id).delete()
    db.delete(asset)
    db.commit()
    from app.rag import delete_ids as rag_delete

    rag_delete("assets", [f"asset-{asset_id}"])
    write_audit(db, user, "delete", "answer_asset", f"删除应答资产 {asset_id}")
    return ApiResponse(data={"id": asset_id})


@router.get("/assets/search", response_model=ApiResponse)
def search_assets(q: str = "", user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    # 资产侧 RAG 语义检索优先，无命中/向量库不可用时回退 LIKE
    from app.rag import query as rag_query

    rows = []
    similarities: dict[int, float] = {}
    if q:
        hits = rag_query("assets", q, n=10, min_similarity=0.15)
        if hits:
            for hit in hits:
                try:
                    similarities[int(str(hit["id"]).replace("asset-", ""))] = hit["similarity"]
                except (TypeError, ValueError):
                    continue
            id_order = {int(str(h["id"]).replace("asset-", "")): h["similarity"] for h in hits}
            db_rows = filter_by_owner(
                db.query(AnswerAsset).filter(AnswerAsset.id.in_(id_order)), AnswerAsset.owner_id, user
            ).all()
            rows = sorted(db_rows, key=lambda a: -id_order.get(a.id, 0))
    if not rows:
        query = filter_by_owner(db.query(AnswerAsset), AnswerAsset.owner_id, user)
        if q and q.strip():
            keyword = q.strip()[:50]
            like = f"%{escape_like(keyword)}%"
            query = query.filter(
                or_(
                    AnswerAsset.requirement_pattern.like(like, escape="\\"),
                    AnswerAsset.content.like(like, escape="\\"),
                )
            )
        rows = query.order_by(AnswerAsset.won.desc(), AnswerAsset.id.desc()).limit(50).all()
    metas = _asset_meta_map(db, {a.id for a in rows})
    data = []
    for asset in rows:
        payload = _asset_payload(asset, metas.get(asset.id))
        if asset.id in similarities:
            payload["similarity"] = similarities[asset.id]
        data.append(payload)
    return ApiResponse(data=data)
