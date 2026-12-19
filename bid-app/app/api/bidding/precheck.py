"""废标/符合性检查清单路由。"""

import re

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.bidding._shared import new_router
from app.core.audit import write_audit
from app.core.deps import get_current_user
from app.db.session import get_db
from app.models.bidding import (
    CheckResult,
    PrecheckConfirm,
    PrecheckItem,
    PrecheckPrice,
    RequirementItem,
)
from app.models.user import User
from app.schemas.common import ApiResponse
from app.services.check import formal_precheck_name
from app.services.project_access import get_project

router = new_router()


FIXED_PRECHECK_ITEMS = ("投标函签字盖章", "份数核对", "密封检查", "报价大小写一致", "电子标书格式")
CN_DIGITS = "零壹贰叁肆伍陆柒捌玖"
CN_UNITS = ("", "拾", "佰", "仟")
CN_BIG_UNITS = ("", "万", "亿", "万亿")


def _cn_section(section: int) -> str:
    text, zero = "", False
    for idx in range(3, -1, -1):
        digit = (section // 10**idx) % 10
        if digit:
            if zero and text:
                text += "零"
            text += CN_DIGITS[digit] + CN_UNITS[idx]
            zero = False
        elif text:
            zero = True
    return text


def _amount_to_cn(amount: float) -> str:
    """金额转中文大写（支持到万亿，精确到分）。"""
    if amount < 0:
        raise ValueError("金额不能为负")
    integer = int(amount)
    cents = int(round((amount - integer) * 100))
    if cents == 100:
        integer, cents = integer + 1, 0
    if integer == 0:
        integer_text = "零"
    else:
        sections, value = [], integer
        while value > 0:
            sections.append(value % 10000)
            value //= 10000
        integer_text, zero_pending = "", False
        for idx in range(len(sections) - 1, -1, -1):
            section = sections[idx]
            if section == 0:
                if integer_text:
                    zero_pending = True
                continue
            if integer_text and (zero_pending or section < 1000):
                integer_text += "零"
            integer_text += _cn_section(section) + CN_BIG_UNITS[idx]
            zero_pending = False
    jiao, fen = cents // 10, cents % 10
    decimal = ""
    if jiao:
        decimal += CN_DIGITS[jiao] + "角"
    elif fen and integer_text:
        decimal += "零"
    if fen:
        decimal += CN_DIGITS[fen] + "分"
    return integer_text + "元" + (decimal or "整")


def _normalize_cn(text: str) -> str:
    value = re.sub(r"\s+", "", text or "")
    value = value.replace("人民币", "").replace("圆", "元")
    if value.endswith("整"):
        value = value[:-1]
    if value.endswith("元"):
        value = value[:-1]
    return value.replace("壹拾", "拾").lstrip("零")


class PriceCheckIn(BaseModel):
    amount: float = Field(gt=0, le=1_000_000_000_000)
    amount_cn: str = Field(min_length=1, max_length=255)


@router.post("/projects/{pid}/precheck/price", response_model=ApiResponse)
def precheck_price_check(
    pid: int,
    body: PriceCheckIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """程序化预检：校验报价数字与中文大写是否一致。"""
    get_project(db, pid, user)
    expected = _amount_to_cn(body.amount)
    matched = _normalize_cn(body.amount_cn) == _normalize_cn(expected)
    row = db.query(PrecheckPrice).filter(PrecheckPrice.project_id == pid).first()
    if row is None:
        row = PrecheckPrice(project_id=pid)
        db.add(row)
    row.amount = body.amount
    row.amount_cn = body.amount_cn.strip()
    row.matched = matched
    item = db.query(PrecheckItem).filter(
        PrecheckItem.project_id == pid, PrecheckItem.item_name == "报价大小写一致"
    ).first()
    if item is not None:
        item.auto_check = True
        item.auto_result = "pass" if matched else "fail"
        item.remark = "" if matched else f"应为：{expected}"
    db.commit()
    write_audit(db, user, "run", "precheck_item", f"项目 {pid} 报价大小写校验：{'通过' if matched else '不一致'}")
    return ApiResponse(
        data={
            "matched": matched,
            "amount": body.amount,
            "expected_cn": expected,
            "actual_cn": body.amount_cn,
        }
    )


@router.get("/projects/{pid}/precheck/price", response_model=ApiResponse)
def precheck_price_get(pid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    get_project(db, pid, user)
    row = db.query(PrecheckPrice).filter(PrecheckPrice.project_id == pid).first()
    return ApiResponse(
        data={
            "amount": row.amount if row else None,
            "amount_cn": row.amount_cn if row else "",
            "matched": row.matched if row else None,
            "expected_cn": _amount_to_cn(row.amount) if row and row.amount else "",
        }
    )


@router.post("/projects/{pid}/precheck/generate", response_model=ApiResponse)
def precheck_generate(pid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    get_project(db, pid, user)
    formal_reqs = (
        db.query(RequirementItem)
        .filter(RequirementItem.project_id == pid, RequirementItem.category == "formal")
        .all()
    )
    existing = {p.item_name for p in db.query(PrecheckItem).filter(PrecheckItem.project_id == pid).all()}
    created = 0
    for name in [formal_precheck_name(r.content) for r in formal_reqs] + list(FIXED_PRECHECK_ITEMS):
        if name in existing:
            continue
        db.add(PrecheckItem(project_id=pid, item_name=name, auto_check=False, auto_result="unknown"))
        existing.add(name)
        created += 1
    db.commit()
    write_audit(db, user, "create", "precheck_item", f"项目 {pid} 生成废标检查项 {created} 条")
    return ApiResponse(data={"created": created})


@router.get("/projects/{pid}/precheck", response_model=ApiResponse)
def precheck_list(pid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    get_project(db, pid, user)
    items = db.query(PrecheckItem).filter(PrecheckItem.project_id == pid).order_by(PrecheckItem.id).all()
    return ApiResponse(
        data={
            "total": len(items),
            "unchecked": sum(1 for i in items if not i.checked),
            "items": [
                {
                    "id": i.id,
                    "item_name": i.item_name,
                    "auto_check": i.auto_check,
                    "auto_result": i.auto_result,
                    "checked": i.checked,
                    "remark": i.remark,
                }
                for i in items
            ],
        }
    )


class PrecheckPatch(BaseModel):
    checked: bool | None = None
    remark: str | None = Field(default=None, max_length=512)


@router.patch("/precheck/{item_id}", response_model=ApiResponse)
def patch_precheck(
    item_id: int,
    body: PrecheckPatch,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    item = db.get(PrecheckItem, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="检查项不存在")
    get_project(db, item.project_id, user)  # 归属校验：检查项必须属于当前用户项目
    if body.checked is not None:
        item.checked = body.checked
    if body.remark is not None:
        item.remark = body.remark
    db.commit()
    write_audit(db, user, "update", "precheck_item", f"更新废标检查项 {item_id}")
    return ApiResponse(data={"id": item.id, "checked": item.checked})


@router.post("/projects/{pid}/precheck/auto-run", response_model=ApiResponse)
def precheck_auto_run(pid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """程序化自动预检：把形式要求的自查结论映射到检查项（不代替人工勾选）。"""
    get_project(db, pid, user)
    items = db.query(PrecheckItem).filter(PrecheckItem.project_id == pid).all()
    reqs = (
        db.query(RequirementItem)
        .filter(RequirementItem.project_id == pid, RequirementItem.category == "formal")
        .all()
    )
    req_by_name = {formal_precheck_name(r.content): r for r in reqs}
    results = {
        r.requirement_id: r
        for r in db.query(CheckResult).filter(CheckResult.project_id == pid).all()
    }
    updated, passed, failed = 0, 0, 0
    price = db.query(PrecheckPrice).filter(PrecheckPrice.project_id == pid).first()
    for item in items:
        req = req_by_name.get(item.item_name)
        if req is None:
            if item.item_name == "报价大小写一致" and price is not None:
                item.auto_check = True
                item.auto_result = "pass" if price.matched else "fail"
                item.remark = "" if price.matched else f"应为：{_amount_to_cn(price.amount)}"
                updated += 1
                if price.matched:
                    passed += 1
                else:
                    failed += 1
            continue
        result = results.get(req.id)
        if result is None:
            continue
        item.auto_check = True
        if result.verdict == "pass":
            item.auto_result = "pass"
            passed += 1
        elif result.verdict in ("fail", "partial"):
            item.auto_result = "fail"
            failed += 1
        else:
            item.auto_result = "unknown"
        updated += 1
    db.commit()
    write_audit(db, user, "run", "precheck_item", f"项目 {pid} 自动预检 {updated} 项")
    return ApiResponse(data={"updated": updated, "auto_pass": passed, "auto_fail": failed})


@router.post("/projects/{pid}/precheck/confirm", response_model=ApiResponse)
def precheck_confirm(pid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    get_project(db, pid, user)
    items = db.query(PrecheckItem).filter(PrecheckItem.project_id == pid).all()
    unchecked = sum(1 for i in items if not i.checked)
    if unchecked > 0:
        raise HTTPException(status_code=400, detail=f"还有 {unchecked} 项未核对完成，无法确认")
    confirm = PrecheckConfirm(
        project_id=pid,
        confirmed_by=user.username,
        total=len(items),
        unchecked=0,
        remark="递交前检查确认",
    )
    db.add(confirm)
    db.commit()
    db.refresh(confirm)
    write_audit(db, user, "update", "precheck_item", f"项目 {pid} 废标检查确认完成（确认单 #{confirm.id}）")
    return ApiResponse(
        data={
            "ok": True,
            "confirm_id": confirm.id,
            "confirmed_by": confirm.confirmed_by,
            "confirmed_at": confirm.created_at,
            "total": confirm.total,
        }
    )


@router.get("/projects/{pid}/precheck/confirmations", response_model=ApiResponse)
def precheck_confirmations(pid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    get_project(db, pid, user)
    rows = (
        db.query(PrecheckConfirm)
        .filter(PrecheckConfirm.project_id == pid)
        .order_by(PrecheckConfirm.id.desc())
        .all()
    )
    return ApiResponse(
        data=[
            {
                "id": r.id,
                "confirmed_by": r.confirmed_by,
                "total": r.total,
                "unchecked": r.unchecked,
                "remark": r.remark,
                "created_at": r.created_at,
            }
            for r in rows
        ]
    )


def _precheck_gate_data(db: Session, project_id: int, project) -> dict:
    """递交门禁统一计算（gate 与 finalize 共用；自动预检失败项即使勾选也计高危）。"""
    items = db.query(PrecheckItem).filter(PrecheckItem.project_id == project_id).all()
    unchecked = sum(1 for i in items if not i.checked)
    high_risk = sum(1 for i in items if i.auto_result == "fail")
    confirm_count = db.query(PrecheckConfirm).filter(PrecheckConfirm.project_id == project_id).count()
    return {
        "stage": project.stage,
        "total": len(items),
        "checked": len(items) - unchecked,
        "unchecked": unchecked,
        "high_risk": high_risk,
        "confirm_count": confirm_count,
        "can_ready": len(items) > 0 and unchecked == 0 and high_risk == 0 and confirm_count > 0,
    }


@router.get("/projects/{pid}/precheck/gate", response_model=ApiResponse)
def precheck_gate(pid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """递交门禁：未勾选项与高危项清零才允许标记可递交。"""
    project = get_project(db, pid, user)
    return ApiResponse(data=_precheck_gate_data(db, pid, project))


@router.post("/projects/{pid}/precheck/finalize", response_model=ApiResponse)
def precheck_finalize(pid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """确认单通过且无漏项/高危项后，将项目置为“待递交”。"""
    project = get_project(db, pid, user)
    data = _precheck_gate_data(db, pid, project)
    if data["total"] == 0:
        raise HTTPException(status_code=400, detail="请先生成废标检查清单")
    if data["unchecked"]:
        raise HTTPException(status_code=400, detail=f"还有 {data['unchecked']} 项未核对完成，无法标记可递交")
    if data["high_risk"]:
        raise HTTPException(status_code=400, detail=f"存在 {data['high_risk']} 项高危预警，请处理后重试")
    if data["confirm_count"] == 0:
        raise HTTPException(status_code=400, detail="请先生成递交前检查确认单")
    project.stage = "ready"
    db.commit()
    write_audit(db, user, "update", "tender_project", f"项目 {pid} 标记为可递交（检查项 {data['total']} 项）")
    return ApiResponse(data={"stage": project.stage, "total": data["total"]})


@router.post("/projects/{pid}/submit", response_model=ApiResponse)
def mark_submitted(pid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """标记已递交：必须已通过递交门禁（stage=ready）。"""
    project = get_project(db, pid, user)
    if project.stage != "ready":
        raise HTTPException(status_code=400, detail="项目尚未通过递交前检查，不能标记已递交")
    project.stage = "submitted"
    db.commit()
    write_audit(db, user, "update", "tender_project", f"项目 {pid} 标记为已递交")
    return ApiResponse(data={"stage": project.stage})
