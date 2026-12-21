"""材料导入→AI 识别→人工确认路由。

AI 识别只生成 pending 建议；人工 confirm 后转 confirmed，标书组装器才读取。
归属维度 project_id + owner_id，禁止跨租户读写。
"""
from datetime import datetime
from pathlib import Path

from fastapi import Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.bidding._shared import new_router, settings
from app.api.bidding.drafts import _extract_format_chapters
from app.core.audit import write_audit
from app.core.deps import get_current_user
from app.core.ownership import parse_owner_id
from app.db.session import get_db
from app.models.bidding import CompanyMaterialFile, MaterialChapterBinding
from app.models.user import User
from app.schemas.common import ApiResponse
from app.services.material_matcher import classify_material
from app.services.project_access import get_project

router = new_router()

MATERIAL_UPLOAD_MAX_BYTES = 20 * 1024 * 1024  # 单材料 20MB
_ALLOWED_SUFFIX = (".pdf", ".docx", ".doc", ".txt", ".png", ".jpg", ".jpeg")


def _project_owner(project) -> int | None:
    return parse_owner_id(getattr(project, "owner_id", None))


def _binding_dict(b: MaterialChapterBinding) -> dict:
    return {
        "id": b.id,
        "project_id": b.project_id,
        "material_id": b.material_id,
        "file_name": b.file_name,
        "file_path": b.file_path,
        "chapter_no": b.chapter_no,
        "chapter_title": b.chapter_title,
        "status": b.status,
        "match_source": b.match_source,
        "confidence": round(b.confidence, 2),
        "summary": b.summary,
        "note": b.note,
        "created_at": b.created_at.isoformat() if b.created_at else None,
        "confirmed_at": b.confirmed_at.isoformat() if b.confirmed_at else None,
    }


@router.post("/projects/{pid}/materials/import", response_model=ApiResponse)
async def import_material(
    pid: int,
    file: UploadFile = File(...),
    use_ai: bool = Form(True),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """导入材料文件：落盘→建企业材料记录→AI 识别→生成 pending 绑定（未确认不进标书）。"""
    project = get_project(db, pid, user)
    owner = _project_owner(project)
    original = Path(file.filename or "material.pdf").name
    if Path(original).suffix.lower() not in _ALLOWED_SUFFIX:
        raise HTTPException(status_code=400, detail=f"材料文件类型不支持，仅允许 {', '.join(_ALLOWED_SUFFIX)}")
    data = await file.read(MATERIAL_UPLOAD_MAX_BYTES + 1)
    if len(data) > MATERIAL_UPLOAD_MAX_BYTES:
        raise HTTPException(status_code=413, detail="材料文件过大（上限 20MB）")

    storage = Path(settings.STORAGE_DIR) / "company_materials" / (str(owner) if owner is not None else "shared")
    storage.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d%H%M%S%f")
    saved_path = storage / f"{ts}_{original}"
    saved_path.write_bytes(data)

    material = CompanyMaterialFile(
        file_name=original,
        material_type="other",
        file_path=str(saved_path),
        remark=f"导入自项目 {pid}，待人工确认章节归属",
    )
    db.add(material)
    db.flush()

    titles = _extract_format_chapters(db, pid)
    result = classify_material(original, str(saved_path), titles, use_ai=use_ai)
    binding = MaterialChapterBinding(
        project_id=pid,
        owner_id=owner,
        material_id=material.id,
        file_name=original,
        file_path=str(saved_path),
        chapter_no=result["chapter_no"],
        chapter_title=result["chapter_title"],
        status="pending",
        match_source=result["match_source"],
        confidence=result["confidence"],
        summary=result["summary"],
        note=result["reason"],
    )
    db.add(binding)
    db.commit()
    db.refresh(binding)
    write_audit(db, user, "create", "material_chapter_binding", f"导入材料 {original}（识别为待确认）")
    return ApiResponse(data=_binding_dict(binding))


@router.get("/projects/{pid}/material-bindings", response_model=ApiResponse)
def list_bindings(
    pid: int,
    status: str | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """列出项目材料绑定。管理员可见全部，普通用户仅本人归属。"""
    project = get_project(db, pid, user)
    query = db.query(MaterialChapterBinding).filter(MaterialChapterBinding.project_id == pid)
    if not user.is_admin:
        owner = _project_owner(project)
        query = query.filter(MaterialChapterBinding.owner_id == owner)
    if status in ("pending", "confirmed", "rejected"):
        query = query.filter(MaterialChapterBinding.status == status)
    rows = query.order_by(MaterialChapterBinding.id.desc()).all()
    return ApiResponse(data=[_binding_dict(b) for b in rows])


class ConfirmIn(BaseModel):
    # pending=撤销确认/驳回，回到待确认；confirmed=确认填入；rejected=驳回
    status: str = Field(pattern="^(pending|confirmed|rejected)$")
    chapter_no: int | None = None
    chapter_title: str | None = None
    note: str | None = None


@router.post("/projects/{pid}/material-bindings/{binding_id}/confirm", response_model=ApiResponse)
def confirm_binding(
    pid: int,
    binding_id: int,
    body: ConfirmIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """人工确认/驳回绑定；确认时可改章节归属。只有 confirmed 会被标书读取。"""
    project = get_project(db, pid, user)
    binding = db.get(MaterialChapterBinding, binding_id)
    if binding is None or binding.project_id != pid:
        raise HTTPException(status_code=404, detail="材料绑定不存在")
    if not user.is_admin and binding.owner_id != _project_owner(project):
        raise HTTPException(status_code=403, detail="无权操作该材料绑定")
    if body.status == "confirmed":
        if body.chapter_no is not None:
            binding.chapter_no = body.chapter_no
        if body.chapter_title is not None:
            binding.chapter_title = body.chapter_title
        if binding.chapter_no is None:
            raise HTTPException(status_code=400, detail="确认前必须指定章节")
        binding.status = "confirmed"
        binding.confirmed_at = datetime.now()
        binding.match_source = "manual" if body.chapter_no is not None else binding.match_source
    elif body.status == "rejected":
        binding.status = "rejected"
        binding.confirmed_at = None
    else:  # pending：撤销确认/驳回，回到待确认；标书组装器不再读取
        binding.status = "pending"
        binding.confirmed_at = None
    if body.note is not None:
        binding.note = body.note[:500]
    db.commit()
    db.refresh(binding)
    write_audit(db, user, "update", "material_chapter_binding", f"{body.status} 材料绑定 {binding_id}")
    return ApiResponse(data=_binding_dict(binding))


@router.delete("/projects/{pid}/material-bindings/{binding_id}", response_model=ApiResponse)
def delete_binding(
    pid: int,
    binding_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """删除绑定（不删原始材料文件）。"""
    project = get_project(db, pid, user)
    binding = db.get(MaterialChapterBinding, binding_id)
    if binding is None or binding.project_id != pid:
        raise HTTPException(status_code=404, detail="材料绑定不存在")
    if not user.is_admin and binding.owner_id != _project_owner(project):
        raise HTTPException(status_code=403, detail="无权删除该材料绑定")
    db.delete(binding)
    db.commit()
    write_audit(db, user, "delete", "material_chapter_binding", f"删除材料绑定 {binding_id}")
    return ApiResponse(data={"deleted": binding_id})
