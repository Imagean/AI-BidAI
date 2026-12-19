"""招标文件上传解析与要求抽取路由。"""

import json
from datetime import datetime
from pathlib import Path

from fastapi import Depends, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.api.bidding._shared import new_router, settings
from app.core.audit import write_audit
from app.core.deps import get_current_user
from app.db.session import get_db
from app.models.bidding import RequirementItem, TenderChunk
from app.models.tender import TenderFile
from app.models.user import User
from app.schemas.common import ApiResponse
from app.services.documents import (
    extract_requirements_service,
    latest_file_version,
    parse_tender_file_service,
    quality_path,
)
from app.services.project_access import get_project

router = new_router()

TENDER_UPLOAD_MAX_BYTES = 50 * 1024 * 1024  # 招标文件单文件上限 50MB（PDF/DOCX 体积较大）


@router.post("/projects/{project_id}/files", response_model=ApiResponse)
def upload_tender_file(
    project_id: int,
    file: UploadFile,
    file_type: str = Form("tender_doc"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    get_project(db, project_id, user)
    if file_type not in ("tender_doc", "attachment", "clarification"):
        raise HTTPException(status_code=400, detail="file_type 仅支持 tender_doc / attachment / clarification")
    storage = Path(settings.STORAGE_DIR) / "tenders"
    storage.mkdir(parents=True, exist_ok=True)
    original = Path(file.filename or "file.pdf").name
    if Path(original).suffix.lower() not in (".pdf", ".docx"):
        raise HTTPException(status_code=400, detail="仅支持 .pdf / .docx 招标文件")
    saved_name = f"{datetime.now().strftime('%Y%m%d%H%M%S%f')}_{original}"
    saved_path = storage / saved_name
    data = file.file.read(TENDER_UPLOAD_MAX_BYTES + 1)
    if len(data) > TENDER_UPLOAD_MAX_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"文件过大，最大支持 {TENDER_UPLOAD_MAX_BYTES // (1024 * 1024)}MB",
        )
    saved_path.write_bytes(data)
    latest = latest_file_version(db, project_id, file_type)
    tender_file = TenderFile(
        project_id=project_id,
        file_type=file_type,
        file_name=original,
        file_path=str(saved_path),
        parse_status="pending",
        version=latest + 1,
    )
    db.add(tender_file)
    db.commit()
    write_audit(db, user, "create", "tender_file", f"上传{file_type}文件 {original}（v{latest + 1}）")
    return ApiResponse(data={"id": tender_file.id, "version": tender_file.version, "file_type": file_type})


@router.get("/projects/{project_id}/files", response_model=ApiResponse)
def list_tender_files(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """项目文件列表：区分招标文件/附件/答疑文件及版本，便于答疑合并追溯。"""
    get_project(db, project_id, user)
    rows = (
        db.query(TenderFile)
        .filter(TenderFile.project_id == project_id)
        .order_by(TenderFile.file_type, TenderFile.version)
        .all()
    )
    return ApiResponse(
        data=[
            {
                "id": f.id,
                "name": f.file_name,
                "file_type": f.file_type,
                "version": f.version,
                "parse_status": f.parse_status,
                "chunks": db.query(func.count(TenderChunk.id)).filter(TenderChunk.file_id == f.id).scalar() or 0,
                "created_at": f.created_at.isoformat() if f.created_at else None,
            }
            for f in rows
        ]
    )


@router.post("/files/{file_id}/parse", response_model=ApiResponse)
def parse_tender_file(file_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    tender_file = db.get(TenderFile, file_id)
    if tender_file is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    get_project(db, tender_file.project_id, user)
    return ApiResponse(data=parse_tender_file_service(file_id, user, db))


@router.get("/files/{file_id}/quality", response_model=ApiResponse)
def get_parse_quality(file_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    tender_file = db.get(TenderFile, file_id)
    if tender_file is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    get_project(db, tender_file.project_id, user)
    path = quality_path(tender_file.file_path)
    if not path.exists():
        return ApiResponse(data={"file_id": file_id, "status": tender_file.parse_status, "quality": None})
    return ApiResponse(
        data={
            "file_id": file_id,
            "status": tender_file.parse_status,
            "quality": json.loads(path.read_text(encoding="utf-8")),
        }
    )


@router.get("/files/{file_id}/raw")
def get_file_raw(file_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """返回招标文件原始文件（前端预览用），限制在存储目录内。"""
    tender_file = db.get(TenderFile, file_id)
    if tender_file is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    get_project(db, tender_file.project_id, user)
    storage_root = Path(settings.STORAGE_DIR).resolve()
    path = Path(tender_file.file_path).resolve()
    if not path.is_relative_to(storage_root):
        raise HTTPException(status_code=400, detail="文件路径非法")
    if not path.exists():
        raise HTTPException(status_code=404, detail="文件已丢失")
    media_type = "application/pdf" if path.suffix.lower() == ".pdf" else (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        if path.suffix.lower() == ".docx" else "application/octet-stream"
    )
    return FileResponse(path, media_type=media_type, filename=tender_file.file_name)


@router.get("/files/{file_id}/chunks", response_model=ApiResponse)
def list_chunks(file_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    tender_file = db.get(TenderFile, file_id)
    if tender_file is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    get_project(db, tender_file.project_id, user)
    chunks = db.query(TenderChunk).filter(TenderChunk.file_id == file_id).order_by(TenderChunk.id).all()
    return ApiResponse(
        data=[
            {"id": c.id, "chapter": c.chapter, "page_no": c.page_no, "content": c.content}
            for c in chunks
        ]
    )


@router.post("/files/{file_id}/extract", response_model=ApiResponse)
def extract_requirements(file_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    tender_file = db.get(TenderFile, file_id)
    if tender_file is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    get_project(db, tender_file.project_id, user)
    return ApiResponse(data=extract_requirements_service(file_id, user, db))


class RequirementPatch(BaseModel):
    confirmed: bool | None = None
    clause_nature: str | None = Field(default=None, pattern="^(star|star_inferred|normal)$")


@router.get("/projects/{project_id}/requirements", response_model=ApiResponse)
def list_requirements(
    project_id: int,
    category: str = "",
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    get_project(db, project_id, user)
    q = db.query(RequirementItem).filter(RequirementItem.project_id == project_id)
    if category:
        q = q.filter(RequirementItem.category == category)
    items = q.order_by(RequirementItem.id).all()
    return ApiResponse(
        data={
            "total": len(items),
            "items": [
                {
                    "id": r.id,
                    "item_no": r.item_no,
                    "clause_nature": r.clause_nature,
                    "category": r.category,
                    "content": r.content,
                    "source_page": r.source_page,
                    "source_quote": r.source_quote,
                    "judge_type": r.judge_type,
                    "judge_value": r.judge_value,
                    "law_citation": r.law_citation,
                    "confidence": r.confidence,
                    "confirmed": r.confirmed,
                }
                for r in items
            ],
        }
    )


@router.patch("/requirements/{requirement_id}", response_model=ApiResponse)
def patch_requirement(
    requirement_id: int,
    body: RequirementPatch,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    item = db.get(RequirementItem, requirement_id)
    if item is None:
        raise HTTPException(status_code=404, detail="要求条目不存在")
    get_project(db, item.project_id, user)
    if body.confirmed is not None:
        item.confirmed = body.confirmed
    if body.clause_nature is not None:
        item.clause_nature = body.clause_nature
    db.commit()
    write_audit(db, user, "update", "requirement_item", f"人工修正要求 {requirement_id}")
    return ApiResponse(data={"id": item.id, "confirmed": item.confirmed, "clause_nature": item.clause_nature})


class RequirementBatchConfirmIn(BaseModel):
    ids: list[int] = Field(default_factory=list)
    all: bool = False
    category: str = ""


@router.post("/projects/{project_id}/requirements/confirm", response_model=ApiResponse)
def batch_confirm_requirements(
    project_id: int,
    body: RequirementBatchConfirmIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """批量确认要求（全选确认）：按 ids 或当前类别全部确认。"""
    get_project(db, project_id, user)
    q = db.query(RequirementItem).filter(RequirementItem.project_id == project_id)
    if body.ids:
        q = q.filter(RequirementItem.id.in_(body.ids))
    elif body.all:
        if body.category:
            q = q.filter(RequirementItem.category == body.category)
    else:
        raise HTTPException(status_code=400, detail="请选择要确认的要求")
    updated = q.update({RequirementItem.confirmed: True}, synchronize_session=False)
    db.commit()
    write_audit(db, user, "update", "requirement_item", f"项目 {project_id} 批量确认要求 {updated} 条")
    return ApiResponse(data={"updated": updated})
