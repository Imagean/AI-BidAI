"""RAG 向量同步服务（招标/企业/法规/标书资产四集合），失败静默降级。"""
from sqlalchemy.orm import Session

from app.models.bidding import TenderChunk
from app.models.tender import TenderFile


def sync_tender_chunks(db: Session, project_id: int) -> bool:
    """招标侧切片入库（解析/抽取后调用，幂等）。"""
    from app.rag import upsert

    file_ids = [f.id for f in db.query(TenderFile).filter(TenderFile.project_id == project_id).all()]
    if not file_ids:
        return False
    chunks = db.query(TenderChunk).filter(TenderChunk.file_id.in_(file_ids)).all()
    return upsert(
        "tender",
        [f"c{c.id}" for c in chunks],
        [c.content for c in chunks],
        [
            {
                "project_id": project_id,
                "file_id": c.file_id,
                "page_no": c.page_no,
                "chapter": c.chapter or "",
            }
            for c in chunks
        ],
    )


def sync_company_row(kind: str, row_id: int, text: str, meta: dict) -> bool:
    """企业侧单条材料入库。"""
    from app.rag import upsert

    meta = {"kind": kind, **meta}
    return upsert("company", [f"{kind}-{row_id}"], [text], [meta])


def sync_law_row(row_id: int, law_name: str, article_no: str, content: str) -> bool:
    """法规侧单条入库。"""
    from app.rag import upsert

    return upsert("law", [f"law-{row_id}"], [content], [{"law_name": law_name, "article_no": article_no}])


def sync_asset_row(row_id: int, title: str, content: str, won: bool) -> bool:
    """标书资产侧单条入库。"""
    from app.rag import upsert

    return upsert("assets", [f"asset-{row_id}"], [f"{title}\n{content}"], [{"title": title, "won": won}])
