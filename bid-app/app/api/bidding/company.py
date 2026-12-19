"""企业资料库路由（资质证书与业绩）。"""

from datetime import date, datetime
from pathlib import Path

from fastapi import Depends, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.api.bidding._shared import new_router, settings
from app.core.compliance import is_demo_record
from app.core.deps import get_current_user
from app.core.ownership import ensure_resource_owner, filter_by_owner
from app.db.session import get_db
from app.models.bidding import CompanyCert, CompanyPerformance
from app.models.user import User
from app.schemas.common import ApiResponse
from app.services.rag_sync import sync_company_row as _sync_company_row

router = new_router()

OCR_UPLOAD_MAX_BYTES = 10 * 1024 * 1024  # 证书扫描图上限 10MB


class CertIn(BaseModel):
    cert_name: str = Field(min_length=1, max_length=255)
    cert_level: str = Field(default="", max_length=64)
    valid_until: date | None = None
    file_path: str = Field(default="", max_length=512)
    remark: str = Field(default="", max_length=512)


class PerformanceIn(BaseModel):
    project_name: str = Field(min_length=1, max_length=255)
    contract_amount: str = Field(default="", max_length=64)
    sign_date: date | None = None
    acceptance: bool = False
    file_path: str = Field(default="", max_length=512)
    remark: str = Field(default="", max_length=512)


@router.get("/company/certs", response_model=ApiResponse)
def list_certs(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    certs = (
        filter_by_owner(db.query(CompanyCert), CompanyCert.owner_id, user)
        .order_by(CompanyCert.id.desc())
        .all()
    )
    return ApiResponse(
        data=[
            {
                "id": c.id,
                "cert_name": c.cert_name,
                "cert_level": c.cert_level,
                "valid_until": c.valid_until,
                "file_path": c.file_path,
                "remark": c.remark,
                "is_demo": is_demo_record(c.remark, bool(getattr(c, "is_demo", False))),
            }
            for c in certs
        ]
    )


@router.post("/company/certs/ocr", response_model=ApiResponse)
def ocr_cert(
    file: UploadFile,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """上传证书扫描件 → OCR 识别 → 返回可编辑的证书字段草稿（不直接入库）。"""
    from app.ocr.cert_ocr import OcrUnavailable, ocr_image, parse_cert_fields

    suffix = Path(file.filename or "cert.png").suffix.lower()
    if suffix not in {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"}:
        raise HTTPException(status_code=400, detail="请上传图片格式的证书扫描件（png/jpg/webp 等）")
    ocr_dir = Path(settings.STORAGE_DIR) / "ocr"
    ocr_dir.mkdir(parents=True, exist_ok=True)
    saved = ocr_dir / f"{datetime.now().strftime('%Y%m%d%H%M%S%f')}{suffix}"
    data = file.file.read(OCR_UPLOAD_MAX_BYTES + 1)
    if len(data) > OCR_UPLOAD_MAX_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"图片过大，最大支持 {OCR_UPLOAD_MAX_BYTES // (1024 * 1024)}MB",
        )
    saved.write_bytes(data)
    try:
        text = ocr_image(str(saved))
    except OcrUnavailable as exc:
        raise HTTPException(status_code=503, detail=f"{exc}；请改为手工录入证书")
    write_audit(db, user, "run", "company_cert", f"证书 OCR 识别 {file.filename}")
    return ApiResponse(data={"file_path": str(saved), **parse_cert_fields(text)})


@router.post("/company/certs", response_model=ApiResponse)
def create_cert(body: CertIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    cert = CompanyCert(**body.model_dump(), owner_id=user.id)
    db.add(cert)
    db.commit()
    _sync_company_row("cert", cert.id, f"资质证书：{cert.cert_name} {cert.cert_level} {cert.remark}",
                      {"name": cert.cert_name, "level": cert.cert_level})
    write_audit(db, user, "create", "company_cert", f"新增资质 {body.cert_name}")
    return ApiResponse(data={"id": cert.id})


@router.delete("/company/certs/{cert_id}", response_model=ApiResponse)
def delete_cert(cert_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    cert = db.get(CompanyCert, cert_id)
    if cert is None:
        raise HTTPException(status_code=404, detail="资质不存在")
    ensure_resource_owner(cert, user, detail="无权删除该资质")
    db.delete(cert)
    db.commit()
    from app.rag import delete_ids

    delete_ids("company", [f"cert-{cert_id}"])
    write_audit(db, user, "delete", "company_cert", f"删除资质 {cert_id}")
    return ApiResponse(data={"id": cert_id})


@router.get("/company/performances", response_model=ApiResponse)
def list_performances(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = (
        filter_by_owner(db.query(CompanyPerformance), CompanyPerformance.owner_id, user)
        .order_by(CompanyPerformance.id.desc())
        .all()
    )
    return ApiResponse(
        data=[
            {
                "id": p.id,
                "project_name": p.project_name,
                "contract_amount": p.contract_amount,
                "sign_date": p.sign_date,
                "acceptance": p.acceptance,
                "file_path": p.file_path,
                "remark": p.remark,
                "is_demo": is_demo_record(p.remark, bool(getattr(p, "is_demo", False))),
            }
            for p in rows
        ]
    )


@router.post("/company/performances", response_model=ApiResponse)
def create_performance(body: PerformanceIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = CompanyPerformance(**body.model_dump(), owner_id=user.id)
    db.add(row)
    db.commit()
    _sync_company_row(
        "performance",
        row.id,
        f"业绩：{row.project_name} 合同额{row.contract_amount} {row.remark}",
        {"name": row.project_name, "amount": row.contract_amount},
    )
    write_audit(db, user, "create", "company_performance", f"新增业绩 {body.project_name}")
    return ApiResponse(data={"id": row.id})


@router.delete("/company/performances/{performance_id}", response_model=ApiResponse)
def delete_performance(
    performance_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    row = db.get(CompanyPerformance, performance_id)
    if row is None:
        raise HTTPException(status_code=404, detail="业绩不存在")
    ensure_resource_owner(row, user, detail="无权删除该业绩")
    db.delete(row)
    db.commit()
    from app.rag import delete_ids

    delete_ids("company", [f"performance-{performance_id}"])
    write_audit(db, user, "delete", "company_performance", f"删除业绩 {performance_id}")
    return ApiResponse(data={"id": performance_id})
