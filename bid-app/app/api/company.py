"""企业资料库扩展（PRD F5）：基本信息/财务、人员证书、通用材料、到期预警、业绩时效校验。"""
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.core.deps import get_current_user
from app.core.ownership import ensure_resource_owner, filter_by_owner
from app.db.session import get_db
from app.models.bidding import CompanyCert, CompanyMaterialFile, CompanyPerformance, CompanyProfile, CompanyStaffCert
from app.models.user import User
from app.schemas.common import ApiResponse
from app.services.check import period_cutoff

router = APIRouter(prefix="/api/company", tags=["company"])


def _sync(kind: str, row_id: int, text: str, meta: dict) -> None:
    """企业侧向量入库（失败静默），复用 bidding 的 sync helper。"""
    try:
        from app.services.rag_sync import sync_company_row

        sync_company_row(kind, row_id, text, meta)
    except Exception:  # noqa: BLE001
        pass


# ---------- 基本信息与财务 ----------
class ProfileIn(BaseModel):
    company_name: str = Field(default="", max_length=255)
    credit_code: str = Field(default="", max_length=64)
    legal_person: str = Field(default="", max_length=64)
    registered_capital: str = Field(default="", max_length=64)
    established_date: date | None = None
    address: str = Field(default="", max_length=255)
    employees: int = Field(default=0, ge=0, le=1000000)
    revenue_last_year: str = Field(default="", max_length=64)
    total_assets: str = Field(default="", max_length=64)
    bank_credit: str = Field(default="", max_length=128)
    remark: str = Field(default="", max_length=512)


def _profile_dict(p: CompanyProfile) -> dict:
    return {
        "company_name": p.company_name,
        "credit_code": p.credit_code,
        "legal_person": p.legal_person,
        "registered_capital": p.registered_capital,
        "established_date": p.established_date,
        "address": p.address,
        "employees": p.employees,
        "revenue_last_year": p.revenue_last_year,
        "total_assets": p.total_assets,
        "bank_credit": p.bank_credit,
        "remark": p.remark,
        "updated_at": p.updated_at,
    }


def _profile_text(p: CompanyProfile) -> str:
    return (
        f"企业基本信息：{p.company_name or '未填写'}；统一社会信用代码 {p.credit_code or '未填写'}；"
        f"法定代表人 {p.legal_person or '未填写'}；注册资本 {p.registered_capital or '未填写'}；"
        f"成立日期 {p.established_date or '未填写'}；员工 {p.employees} 人；"
        f"上年营业收入 {p.revenue_last_year or '未填写'}；总资产 {p.total_assets or '未填写'}；"
        f"银行资信 {p.bank_credit or '未填写'}。"
    )


@router.get("/profile", response_model=ApiResponse)
def get_profile(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = db.query(CompanyProfile).order_by(CompanyProfile.id).first()
    return ApiResponse(data=_profile_dict(row) if row else None)


@router.put("/profile", response_model=ApiResponse)
def put_profile(body: ProfileIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = db.query(CompanyProfile).order_by(CompanyProfile.id).first()
    if row is None:
        row = CompanyProfile()
        db.add(row)
    for key, value in body.model_dump().items():
        setattr(row, key, value)
    db.commit()
    db.refresh(row)
    _sync("profile", row.id, _profile_text(row), {"kind": "profile", "company": row.company_name})
    write_audit(db, user, "update", "company_profile", "更新企业基本信息/财务画像")
    return ApiResponse(data=_profile_dict(row))


# ---------- 人员证书 ----------
class StaffCertIn(BaseModel):
    staff_name: str = Field(min_length=1, max_length=64)
    cert_name: str = Field(min_length=1, max_length=255)
    cert_no: str = Field(default="", max_length=128)
    valid_until: date | None = None
    file_path: str = Field(default="", max_length=512)
    remark: str = Field(default="", max_length=512)


def _staff_dict(c: CompanyStaffCert) -> dict:
    return {
        "id": c.id,
        "staff_name": c.staff_name,
        "cert_name": c.cert_name,
        "cert_no": c.cert_no,
        "valid_until": c.valid_until,
        "file_path": c.file_path,
        "remark": c.remark,
    }


@router.get("/staff-certs", response_model=ApiResponse)
def list_staff_certs(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = (
        filter_by_owner(db.query(CompanyStaffCert), CompanyStaffCert.owner_id, user)
        .order_by(CompanyStaffCert.id.desc())
        .all()
    )
    return ApiResponse(data=[_staff_dict(r) for r in rows])


@router.post("/staff-certs", response_model=ApiResponse)
def create_staff_cert(body: StaffCertIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = CompanyStaffCert(**body.model_dump(), owner_id=user.id)
    db.add(row)
    db.commit()
    db.refresh(row)
    _sync(
        "staff_cert",
        row.id,
        f"人员证书：{row.staff_name} {row.cert_name} {row.cert_no} 有效期至{row.valid_until or '未知'} {row.remark}",
        {"kind": "staff_cert", "staff": row.staff_name, "cert": row.cert_name},
    )
    write_audit(db, user, "create", "company_staff_cert", f"新增人员证书 {row.staff_name}-{row.cert_name}")
    return ApiResponse(data=_staff_dict(row))


@router.delete("/staff-certs/{cert_id}", response_model=ApiResponse)
def delete_staff_cert(cert_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = db.get(CompanyStaffCert, cert_id)
    if row is None:
        raise HTTPException(status_code=404, detail="人员证书不存在")
    ensure_resource_owner(row, user, detail="无权删除该人员证书")
    db.delete(row)
    db.commit()
    write_audit(db, user, "delete", "company_staff_cert", f"删除人员证书 {cert_id}")
    return ApiResponse(data={"deleted": cert_id})


# ---------- 通用材料文件 ----------
class MaterialIn(BaseModel):
    file_name: str = Field(min_length=1, max_length=255)
    material_type: str = Field(default="other", pattern="^(basic|finance|tax|social|other)$")
    file_path: str = Field(default="", max_length=512)
    remark: str = Field(default="", max_length=512)


def _material_dict(m: CompanyMaterialFile) -> dict:
    return {
        "id": m.id,
        "file_name": m.file_name,
        "material_type": m.material_type,
        "file_path": m.file_path,
        "remark": m.remark,
        "created_at": m.created_at,
    }


@router.get("/material-files", response_model=ApiResponse)
def list_materials(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.query(CompanyMaterialFile).order_by(CompanyMaterialFile.id.desc()).all()
    return ApiResponse(data=[_material_dict(r) for r in rows])


@router.post("/material-files", response_model=ApiResponse)
def create_material(body: MaterialIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = CompanyMaterialFile(**body.model_dump())
    db.add(row)
    db.commit()
    db.refresh(row)
    _sync(
        "material",
        row.id,
        f"企业材料（{row.material_type}）：{row.file_name} {row.remark}",
        {"kind": "material", "type": row.material_type},
    )
    write_audit(db, user, "create", "company_material_file", f"新增企业材料 {row.file_name}")
    return ApiResponse(data=_material_dict(row))


@router.delete("/material-files/{material_id}", response_model=ApiResponse)
def delete_material(material_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = db.get(CompanyMaterialFile, material_id)
    if row is None:
        raise HTTPException(status_code=404, detail="材料文件不存在")
    db.delete(row)
    db.commit()
    write_audit(db, user, "delete", "company_material_file", f"删除企业材料 {material_id}")
    return ApiResponse(data={"deleted": material_id})


# ---------- 到期预警 ----------
@router.get("/expiring", response_model=ApiResponse)
def expiring(
    days: int = Query(default=90, ge=0, le=3650),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """证书/人员证书到期预警：已过期与 N 天内到期。"""
    today = date.today()
    rows = []
    for c in filter_by_owner(
        db.query(CompanyCert).filter(CompanyCert.valid_until.isnot(None)), CompanyCert.owner_id, user
    ).all():
        left = (c.valid_until - today).days
        if left <= days:
            rows.append(
                {
                    "type": "资质证书",
                    "name": c.cert_name,
                    "valid_until": c.valid_until,
                    "days_left": left,
                    "status": "expired" if left < 0 else "expiring",
                }
            )
    for c in filter_by_owner(
        db.query(CompanyStaffCert).filter(CompanyStaffCert.valid_until.isnot(None)),
        CompanyStaffCert.owner_id,
        user,
    ).all():
        left = (c.valid_until - today).days
        if left <= days:
            rows.append(
                {
                    "type": "人员证书",
                    "name": f"{c.staff_name}-{c.cert_name}",
                    "valid_until": c.valid_until,
                    "days_left": left,
                    "status": "expired" if left < 0 else "expiring",
                }
            )
    rows.sort(key=lambda x: x["days_left"])
    return ApiResponse(data={"days": days, "total": len(rows), "items": rows})


# ---------- 业绩时效校验 ----------
@router.get("/performances/valid", response_model=ApiResponse)
def valid_performances(
    deadline: date | None = None,
    years: int = Query(default=3, ge=1, le=20),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """按投标截止日回算 N 年内业绩（PRD F5 时效性校验）。"""
    end = deadline or date.today()
    cutoff = period_cutoff(end, years)
    rows = []
    for p in filter_by_owner(
        db.query(CompanyPerformance), CompanyPerformance.owner_id, user
    ).order_by(CompanyPerformance.id.desc()).all():
        in_range = bool(p.sign_date and cutoff <= p.sign_date <= end)
        rows.append(
            {
                "id": p.id,
                "project_name": p.project_name,
                "contract_amount": p.contract_amount,
                "sign_date": p.sign_date,
                "acceptance": bool(p.acceptance),
                "in_range": in_range,
            }
        )
    return ApiResponse(
        data={
            "deadline": end,
            "years": years,
            "cutoff": cutoff,
            "total": len(rows),
            "in_range": sum(1 for r in rows if r["in_range"]),
            "items": rows,
        }
    )
