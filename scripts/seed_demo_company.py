"""补齐演示用企业资料：基本信息、人员证书、企业材料。

幂等：已存在同名记录时跳过；--force 时覆盖企业基本信息。
用法：
    python scripts/seed_demo_company.py
    python scripts/seed_demo_company.py --force
"""
import argparse
import os
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bid-app"))
os.environ.setdefault("DATABASE_URL", f"sqlite:///{(ROOT / 'bid-app/bid.db').as_posix()}")

from app.db.session import SessionLocal  # noqa: E402
from app.models.bidding import (  # noqa: E402
    CompanyMaterialFile,
    CompanyProfile,
    CompanyStaffCert,
)

PROFILE = {
    "company_name": "智标科技（演示）有限公司",
    "credit_code": "91440101MA5DEMO001",
    "legal_person": "陈立",
    "registered_capital": "5000万元",
    "established_date": date(2016, 5, 18),
    "address": "广州市天河区科韵路 16 号信息港 A 座 12 层",
    "employees": 180,
    "revenue_last_year": "1.26亿元",
    "total_assets": "9800万元",
    "bank_credit": "AAA（招商银行广州分行）",
    "remark": "演示数据：面向政务、医疗、教育行业的软件与智能化工程服务商",
}

STAFF_CERTS = [
    ("张伟", "一级建造师（机电工程）", "粤144202300001", date(2027, 8, 31)),
    ("李娜", "信息系统项目管理师", "2023110100123", date(2027, 12, 31)),
    ("王强", "注册安全工程师", "2022033000456", date(2026, 12, 31)),
    ("赵敏", "高级工程师（电子信息）", "粤高职证字第 2021008 号", date(2028, 6, 30)),
]

MATERIAL_FILES = [
    ("营业执照（副本）.pdf", "basic", "演示占位：统一社会信用代码 91440101MA5DEMO001"),
    ("近三年审计报告.pdf", "finance", "演示占位：2023-2025 年度审计报告"),
    ("2025年度纳税证明.pdf", "tax", "演示占位：纳税信用 A 级"),
    ("近三个月社保缴纳证明.pdf", "social", "演示占位：180 人参保"),
]


def main() -> int:
    parser = argparse.ArgumentParser(description="补齐演示企业资料")
    parser.add_argument("--force", action="store_true", help="覆盖企业基本信息")
    args = parser.parse_args()

    created = {"profile": 0, "staff": 0, "material": 0}
    with SessionLocal() as db:
        profile = db.query(CompanyProfile).first()
        if profile is None:
            db.add(CompanyProfile(**PROFILE))
            created["profile"] = 1
        elif args.force:
            for key, value in PROFILE.items():
                setattr(profile, key, value)

        for staff_name, cert_name, cert_no, valid_until in STAFF_CERTS:
            exists = (
                db.query(CompanyStaffCert)
                .filter(CompanyStaffCert.staff_name == staff_name, CompanyStaffCert.cert_name == cert_name)
                .first()
            )
            if exists is None:
                db.add(
                    CompanyStaffCert(
                        staff_name=staff_name,
                        cert_name=cert_name,
                        cert_no=cert_no,
                        valid_until=valid_until,
                        remark="演示数据",
                    )
                )
                created["staff"] += 1

        for file_name, material_type, remark in MATERIAL_FILES:
            exists = db.query(CompanyMaterialFile).filter(CompanyMaterialFile.file_name == file_name).first()
            if exists is None:
                db.add(
                    CompanyMaterialFile(
                        file_name=file_name,
                        material_type=material_type,
                        file_path=f"demo/company/{file_name}",
                        remark=remark,
                    )
                )
                created["material"] += 1

        db.commit()

    print(
        f"企业资料补齐完成：基本信息 +{created['profile']}，人员证书 +{created['staff']}，企业材料 +{created['material']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
