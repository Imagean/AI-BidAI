"""公告管理：批量导入（Excel/PDF）、模板下载、详情、转正式项目。

对应 PRD F1 商机雷达的数据入口：公告由人工批量导入（不爬虫），AI 匹配在 W2 接入。
"""
import io
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.core.config import get_settings
from app.core.deps import get_current_user
from app.core.llm import llm_chat, parse_llm_object
from app.core.ownership import filter_by_owner
from app.core.platform_config import DEFAULT_CONFIGS, get_config_value
from app.core.timeutil import local_to_utc
from app.db.session import get_db
from app.models.tender import Announcement, BidCalendar, Opportunity, TenderProject
from app.models.user import User
from app.schemas.common import ApiResponse
from app.services.notices import push_notice

router = APIRouter(prefix="/api/announcements", tags=["announcements"])

settings = get_settings()

TEMPLATE_COLUMNS = ["标题*", "来源", "地区", "行业", "预算", "发布日期", "截止日期", "摘要"]
REQUIRED_COLUMN = "标题*"


def _parse_date(value) -> date | None:
    """宽容解析：兼容 openpyxl 的 datetime 与常见字符串格式。"""
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y年%m月%d日"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _gen_template() -> StreamingResponse:
    wb = Workbook()
    ws = wb.active
    ws.title = "公告导入"
    ws.append(TEMPLATE_COLUMNS)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    ws.append(["某单位办公楼装修项目招标公告", "某省政府采购网", "江苏", "工程", "500万元", "2026-12-01", "2026-12-20", "摘要示例：具备建筑装修装饰二级以上资质"])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=announcement_template.xlsx"},
    )


@router.get("/import-template")
def download_template(user: User = Depends(get_current_user)):
    return _gen_template()


@router.post("/import-excel", response_model=ApiResponse)
async def import_excel(
    file: UploadFile,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Excel 批量导入公告。列头须与模板一致；单行错误跳过并逐条报告。"""
    if not file.filename.endswith((".xlsx", ".xlsm")):
        raise HTTPException(status_code=400, detail="请上传 .xlsx 文件")
    try:
        wb = load_workbook(io.BytesIO(await file.read()), read_only=True, data_only=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"文件解析失败：{exc}")

    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        raise HTTPException(status_code=400, detail="文件为空")
    header = [str(h).strip() if h is not None else "" for h in rows[0]]
    if REQUIRED_COLUMN not in header:
        raise HTTPException(status_code=400, detail=f"缺少必填列「{REQUIRED_COLUMN}」，请使用标准模板")

    col = {name: i for i, name in enumerate(header)}

    def _get(row, name):
        i = col.get(name)
        return row[i] if i is not None and i < len(row) else None

    imported, errors = 0, []
    for line_no, row in enumerate(rows[1:], start=2):
        if all(v in (None, "") for v in row):
            continue
        title = _get(row, REQUIRED_COLUMN)
        if not title:
            errors.append(f"第{line_no}行：缺少标题")
            continue
        exists = db.query(Announcement).filter(Announcement.title == str(title).strip()).first()
        if exists:
            errors.append(f"第{line_no}行：标题重复已跳过")
            continue
        db.add(
            Announcement(
                title=str(title).strip(),
                source=str(_get(row, "来源") or "").strip(),
                region=str(_get(row, "地区") or "").strip(),
                industry=str(_get(row, "行业") or "").strip(),
                budget=str(_get(row, "预算") or "").strip(),
                publish_date=_parse_date(_get(row, "发布日期")),
                deadline=_parse_date(_get(row, "截止日期")),
                summary=str(_get(row, "摘要") or "").strip(),
            )
        )
        imported += 1
    db.commit()
    write_audit(db, user, "import", "announcement", f"Excel导入公告 {imported} 条，跳过 {len(errors)} 条")
    return ApiResponse(data={"imported": imported, "skipped": len(errors), "errors": errors[:50]})


@router.post("/import-pdf", response_model=ApiResponse)
async def import_pdf(
    file: UploadFile,
    title: str = Form(...),
    source: str = Form(""),
    region: str = Form(""),
    industry: str = Form(""),
    budget: str = Form(""),
    publish_date: date | None = Form(None),
    deadline: date | None = Form(None),
    summary: str = Form(""),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """单条公告 + 公告PDF文件上传（W1 仅存储登记，解析在 W2 接入文档链路）。"""
    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="请上传 .pdf 公告文件")
    if db.query(Announcement).filter(Announcement.title == title.strip()).first():
        raise HTTPException(status_code=400, detail="同名公告已存在")

    save_dir = Path(settings.STORAGE_DIR) / "announcements"
    save_dir.mkdir(parents=True, exist_ok=True)
    safe_name = f"{datetime.now().strftime('%Y%m%d%H%M%S')}_{Path(file.filename).name}"
    file_path = save_dir / safe_name
    file_path.write_bytes(await file.read())

    announcement = Announcement(
        title=title.strip(),
        source=source.strip(),
        region=region.strip(),
        industry=industry.strip(),
        budget=budget.strip(),
        publish_date=publish_date,
        deadline=deadline,
        summary=summary.strip(),
        file_path=str(file_path),
    )
    db.add(announcement)
    db.commit()
    write_audit(db, user, "import", "announcement", f"PDF导入公告「{title}」")
    return ApiResponse(data={"id": announcement.id, "file_path": str(file_path)})


@router.get("/{announcement_id}", response_model=ApiResponse)
def get_announcement(announcement_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    a = db.query(Announcement).filter(Announcement.id == announcement_id).first()
    if a is None:
        raise HTTPException(status_code=404, detail="公告不存在")
    return ApiResponse(
        data={
            "id": a.id,
            "title": a.title,
            "source": a.source,
            "region": a.region,
            "industry": a.industry,
            "budget": a.budget,
            "publish_date": a.publish_date,
            "deadline": a.deadline,
            "summary": a.summary,
            "file_path": a.file_path,
            "match_status": a.match_status,
            "match_score": a.match_score,
            "match_reason": a.match_reason,
        }
    )


@router.post("/{announcement_id}/to-project", response_model=ApiResponse)
def convert_to_project(
    announcement_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """商机转正式招标项目：创建项目 + 商机记录，公告标记为已匹配。"""
    a = db.query(Announcement).filter(Announcement.id == announcement_id).first()
    if a is None:
        raise HTTPException(status_code=404, detail="公告不存在")
    if a.match_status == "matched":
        raise HTTPException(status_code=400, detail="该公告已转为项目")

    from app.services.project_meta import extract_project_meta

    meta = extract_project_meta(f"{a.title}\n{a.summary or ''}")
    deadline = a.deadline
    if deadline is None and meta.get("submit_deadline"):
        try:
            deadline = date.fromisoformat(meta["submit_deadline"])
        except ValueError:
            deadline = None
    project = TenderProject(
        name=a.title,
        tender_no=meta.get("tender_no", ""),
        tenderer=meta.get("tenderer") or a.source,
        region=a.region,
        industry=a.industry,
        budget=a.budget or meta.get("budget", ""),
        status="following",
        submit_deadline=deadline,
        owner_id=user.id,
    )
    db.add(project)
    db.flush()
    if deadline:
        events = [
            ("clarify", f"{a.title} 答疑截止", local_to_utc(deadline - timedelta(days=7), time(17, 0))),
            ("submit", f"{a.title} 递交截止", local_to_utc(deadline, time(23, 59))),
            ("open", f"{a.title} 开标", local_to_utc(deadline + timedelta(days=1), time(9, 30))),
        ]
        for event_type, event_name, event_time in events:
            db.add(BidCalendar(project_id=project.id, event_type=event_type, event_name=event_name, event_time=event_time))
    opportunity = Opportunity(announcement_id=a.id, project_id=project.id, status="converted")
    db.add(opportunity)
    a.match_status = "matched"
    db.commit()
    push_notice(db, user.id, f"商机已转项目：{project.name}", f"公告「{a.title}」已转为正式招标项目 #{project.id}，请上传招标文件并解析。", "info")
    write_audit(db, user, "convert", "announcement", f"公告「{a.title}」转为项目 {project.id}")
    return ApiResponse(data={"project_id": project.id, "opportunity_id": opportunity.id})


# ---------- AI 商机匹配（PRD F1：画像比对 + 匹配度评分） ----------
import re as _re


def _match_weights(profile: dict | None) -> dict[str, float]:
    """F16 商机画像权重，非法值回退 F16 默认配置（单一来源，合计 100）。"""
    default = DEFAULT_CONFIGS["opportunity_profile"]["value"]["weights"]
    raw = (profile or {}).get("weights") or {}
    weights = {}
    for key, default_value in default.items():
        try:
            weights[key] = max(0.0, float(raw.get(key, default_value)))
        except (TypeError, ValueError):
            weights[key] = float(default_value)
    return weights


def _match_score_rule(a: Announcement, certs: list, performances: list, profile: dict | None = None) -> tuple[int, str]:
    """规则打分（确定性）：按 F16 画像权重计算资质/业绩/行业/地区/预算/截止时间。"""
    text = f"{a.title} {a.summary or ''} {a.industry or ''}"
    w = _match_weights(profile)
    reasons = []
    score = 0.0

    hit_certs = [c.cert_name for c in certs if any(word in text for word in _re.findall(r"[\u4e00-\u9fa5A-Za-z0-9]{2,8}", c.cert_name or ""))]
    if certs:
        ratio = len(hit_certs) / len(certs)
        cert_score = round(w["cert"] * min(1.0, ratio + 0.3 if hit_certs else 0.0))
        score += cert_score
        reasons.append(f"资质匹配 {'、'.join(hit_certs[:3]) or '无命中'}（{cert_score}/{int(w['cert'])}）")

    if performances:
        perf_words = set()
        for p in performances:
            perf_words.update(word for word in _re.findall(r"[\u4e00-\u9fa5]{2,4}", p.project_name or "") if len(word) >= 2)
        overlap = sum(1 for word in perf_words if word in text)
        perf_score = round(w["performance"] * min(1.0, overlap / 3))
        score += perf_score
        reasons.append(f"业绩领域词命中 {overlap} 个（{perf_score}/{int(w['performance'])}）")

    industries = (profile or {}).get("industries") or []
    if a.industry:
        hit_industry = (not industries) or any(i and (i in a.industry or a.industry in i) for i in industries)
        industry_score = round(w["industry"] if hit_industry else w["industry"] * 0.5)
        score += industry_score
        reasons.append(f"行业「{a.industry}」{'重点领域' if hit_industry else '非重点领域'}（{industry_score}/{int(w['industry'])}）")

    regions = (profile or {}).get("regions") or []
    if a.region:
        hit_region = (not regions) or any(r and r in a.region for r in regions)
        region_score = round(w["region"] if hit_region else w["region"] * 0.5)
        score += region_score
        reasons.append(f"地区「{a.region}」{'重点区域' if hit_region else '非重点区域'}（{region_score}/{int(w['region'])}）")

    if a.budget:
        score += w["budget"]
        reasons.append(f"预算已知（{int(w['budget'])}/{int(w['budget'])}）")
    if a.deadline:
        score += w["deadline"]
        reasons.append(f"截止时间明确（{int(w['deadline'])}/{int(w['deadline'])}）")
    return min(round(score), 100), "；".join(reasons) or "企业画像为空，无法匹配"


def _match_opportunity(a: Announcement, certs: list, performances: list, profile: dict | None = None) -> dict:
    """单条公告商机匹配：规则打分确定性兜底，LLM 增强归因（纯计算，不访问数据库）。"""
    score, reason = _match_score_rule(a, certs, performances, profile)

    if settings.LLM_API_KEY:
        cert_lines = "\n".join(f"- {c.cert_name}（{c.cert_level}）" for c in certs) or "-（无）"
        perf_lines = "\n".join(f"- {p.project_name}" for p in performances[:10]) or "-（无）"
        prompt = (
            "你是投标商机评估专家。根据【企业资质画像】评估该公告是否值得投标，输出匹配度 0-100。\n"
            '只输出JSON：{"score": 0, "reason": "80字内：匹配点/缺口"}\n'
            f"【企业资质画像】\n{cert_lines}\n【近年业绩】\n{perf_lines}\n"
            f"【公告】标题：{a.title}；地区：{a.region}；行业：{a.industry}；预算：{a.budget}；摘要：{a.summary or '无'}"
        )
        raw = llm_chat(prompt, timeout=60.0, scene="opportunity")
        obj = parse_llm_object(raw)
        if obj:
            try:
                llm_score = min(max(int(obj.get("score", score)), 0), 100)
                # LLM 分与规则分加权融合（规则 40% + LLM 60%），保证确定性下界
                score = round(score * 0.4 + llm_score * 0.6)
                llm_reason = str(obj.get("reason", ""))[:120]
                if llm_reason:
                    reason = f"AI 评估：{llm_reason}（规则分佐证：{reason}）"
            except (ValueError, TypeError):
                pass

    a.match_score = score
    a.match_reason = reason
    try:
        threshold = float((profile or {}).get("threshold", 60))
    except (TypeError, ValueError):
        threshold = 60.0
    a.match_status = "candidate" if score >= threshold else "unmatched"
    return {"id": a.id, "title": a.title, "match_score": score, "match_status": a.match_status, "match_reason": reason}


@router.post("/match", response_model=ApiResponse)
def run_match(
    announcement_id: int | None = None,
    force: bool = False,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """AI 商机匹配：默认只评估待匹配（pending）公告，force=True 时全量重算。"""
    from app.models.bidding import CompanyCert, CompanyPerformance

    q = db.query(Announcement)
    if announcement_id:
        q = q.filter(Announcement.id == announcement_id)
    elif force:
        q = q.filter(Announcement.match_status != "matched")
    else:
        q = q.filter(Announcement.match_status == "pending")
    rows = q.all()
    if not rows:
        return ApiResponse(data={"matched": 0, "items": []})
    profile = get_config_value(db, "opportunity_profile")
    certs = filter_by_owner(db.query(CompanyCert), CompanyCert.owner_id, user).all()
    performances = filter_by_owner(db.query(CompanyPerformance), CompanyPerformance.owner_id, user).all()
    # 公告间互不依赖，按并发上限调用 LLM；数据库写入统一回主线程提交
    with ThreadPoolExecutor(max_workers=4) as pool:
        items = list(pool.map(lambda a: _match_opportunity(a, certs, performances, profile), rows))
    items.sort(key=lambda x: -x["match_score"])
    db.commit()
    write_audit(db, user, "run", "announcement", f"商机匹配 {len(rows)} 条，Top1：{items[0]['title']}（{items[0]['match_score']}）")
    return ApiResponse(data={"matched": len(items), "items": items})
