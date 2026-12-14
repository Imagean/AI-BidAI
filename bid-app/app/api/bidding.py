"""投标智能分析模块：解析/抽取/快评/自查/评分/废标/草稿/资产/法规/竞对/Agent/任务/配置。

规则引擎优先（不依赖 LLM）；配置了 LLM_API_KEY 时尝试调用 model-gateway 增强，失败静默回退规则版。
"""
import io
import json
import logging
import re
import uuid
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.api.auth import write_audit
from app.core.config import get_settings
from app.core.deps import get_current_user, require_admin
from app.core.platform_config import DEFAULT_CONFIGS, get_config_value, list_configs
from app.db.session import get_db
from app.models.bidding import (
    AnswerAsset,
    AnswerAssetMeta,
    AwardRecord,
    BidDocVersion,
    BidDraft,
    CheckReport,
    CheckResult,
    CompanyCert,
    CompanyPerformance,
    CompanyProfile,
    CompanyStaffCert,
    LawDoc,
    PrecheckConfirm,
    PrecheckItem,
    PrecheckPrice,
    ProjectTask,
    RequirementItem,
    ScoreCalc,
    ScoreItem,
    ScoreModel,
    ScoreScenario,
    SystemConfig,
    TenderChunk,
)
from app.models.tender import TenderFile, TenderProject
from app.models.user import User
from app.schemas.common import ApiResponse

logger = logging.getLogger(__name__)
settings = get_settings()

router = APIRouter(prefix="/api", tags=["bidding"])

DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


# ---------- 通用辅助 ----------
def _get_project(db: Session, project_id: int) -> TenderProject:
    project = db.get(TenderProject, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    return project


def _llm_chat(prompt: str, timeout: float = 60.0, scene: str = "default") -> str | None:
    """调用 model-gateway 的 LLM 能力；scene 决定 F19 场景路由，失败静默返回 None。"""
    if not settings.LLM_API_KEY:
        return None
    try:
        resp = httpx.post(
            settings.LLM_GATEWAY_URL,
            json={"messages": [{"role": "user", "content": prompt}], "scene": scene},
            headers={"X-API-Key": settings.GATEWAY_API_KEY} if settings.GATEWAY_API_KEY else None,
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json()
        data = payload.get("data") or {}
        return data.get("content") or None
    except Exception:  # noqa: BLE001 静默回退规则引擎
        logger.warning("LLM gateway 调用失败，回退规则引擎")
        return None


# ---------- RAG 向量同步（Chroma 四集合，失败静默降级） ----------
def _sync_tender_chunks(db: Session, project_id: int) -> bool:
    """招标侧切片入库（解析/抽取后调用，幂等）。"""
    from app.models.tender import TenderFile
    from app.rag import upsert

    file_ids = [f.id for f in db.query(TenderFile).filter(TenderFile.project_id == project_id).all()]
    if not file_ids:
        return False
    chunks = db.query(TenderChunk).filter(TenderChunk.file_id.in_(file_ids)).all()
    return upsert(
        "tender",
        [f"c{c.id}" for c in chunks],
        [c.content for c in chunks],
        [{"project_id": project_id, "file_id": c.file_id, "page_no": c.page_no, "chapter": c.chapter or ""} for c in chunks],
    )


def _sync_company_row(kind: str, row_id: int, text: str, meta: dict) -> bool:
    """企业侧单条材料入库。"""
    from app.rag import upsert

    meta = {"kind": kind, **meta}
    return upsert("company", [f"{kind}-{row_id}"], [text], [meta])


def _sync_law_row(row_id: int, law_name: str, article_no: str, content: str) -> bool:
    """法规侧单条入库。"""
    from app.rag import upsert

    return upsert("law", [f"law-{row_id}"], [content], [{"law_name": law_name, "article_no": article_no}])


def _sync_asset_row(row_id: int, title: str, content: str, won: bool) -> bool:
    """标书资产侧单条入库。"""
    from app.rag import upsert

    return upsert("assets", [f"asset-{row_id}"], [f"{title}\n{content}"], [{"title": title, "won": won}])


EXTRACT_SYSTEM_PROMPT = """你是招投标文件分析专家。从给定的招标文件文本中抽取全部"要求条款"（对投标人提出的资格、业绩、财务、技术、形式、评分等要求）。
只输出一个JSON数组，不要任何解释或markdown代码块，每个元素格式：
{"content": "要求原文", "clause_nature": "star|star_inferred|normal", "category": "qualification|performance|finance|tech|formal|score", "judge_type": "boolean|numeric|document", "judge_value": "数值阈值或空字符串"}
规则：带★或明确写"实质性要求"的条款用star；写了"实质性"但无★用star_inferred；数值型阈值（如"不少于3个"）judge_type=numeric且judge_value填数字；形式要求（签字盖章/密封/份数）用formal。"""


def _llm_extract_requirements(chunks) -> list[dict] | None:
    """LLM 抽取要求条款，返回规范化 dict 列表；失败返回 None（回退规则）。"""
    if not settings.LLM_API_KEY or not chunks:
        return None
    # 拼接文本（带页码标记），超长截断
    lines = [f"[P{c.page_no}] {c.content.strip()}" for c in chunks if c.content.strip()]
    text = "\n".join(lines)[:12000]
    prompt = f"{EXTRACT_SYSTEM_PROMPT}\n\n招标文件文本：\n{text}"
    raw = _llm_chat(prompt, timeout=120.0, scene="extract")
    if not raw:
        return None
    # 容错解析：截取第一个 [ 到最后一个 ]
    start, end = raw.find("["), raw.rfind("]")
    if start < 0 or end <= start:
        return None
    try:
        import json

        arr = json.loads(raw[start : end + 1])
    except (ValueError, TypeError):
        return None
    valid_cats = {"qualification", "performance", "finance", "tech", "formal", "score"}
    valid_natures = {"star", "star_inferred", "normal"}
    valid_judges = {"boolean", "numeric", "document"}
    out: list[dict] = []
    for it in arr if isinstance(arr, list) else []:
        if not isinstance(it, dict) or not str(it.get("content", "")).strip():
            continue
        content = str(it["content"]).strip()
        # [P12] 前缀还原页码
        source_page = 0
        if content.startswith("[P") and "]" in content[:8]:
            try:
                source_page = int(content[2 : content.index("]")])
                content = content[content.index("]") + 1 :].strip()
            except ValueError:
                pass
        out.append(
            {
                "content": content,
                "clause_nature": it.get("clause_nature") if it.get("clause_nature") in valid_natures else "normal",
                "category": it.get("category") if it.get("category") in valid_cats else "tech",
                "judge_type": it.get("judge_type") if it.get("judge_type") in valid_judges else "document",
                "judge_value": str(it.get("judge_value") or ""),
                "source_page": source_page,
            }
        )
    return out or None


# ---------- 1. 文件上传与解析 ----------
@router.post("/projects/{project_id}/files", response_model=ApiResponse)
def upload_tender_file(
    project_id: int,
    file: UploadFile,
    file_type: str = Form("tender_doc"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _get_project(db, project_id)
    if file_type not in ("tender_doc", "attachment", "clarification"):
        raise HTTPException(status_code=400, detail="file_type 仅支持 tender_doc / attachment / clarification")
    storage = Path(settings.STORAGE_DIR) / "tenders"
    storage.mkdir(parents=True, exist_ok=True)
    original = Path(file.filename or "file.pdf").name
    if Path(original).suffix.lower() not in (".pdf", ".docx"):
        raise HTTPException(status_code=400, detail="仅支持 .pdf / .docx 招标文件")
    saved_name = f"{datetime.now().strftime('%Y%m%d%H%M%S%f')}_{original}"
    saved_path = storage / saved_name
    saved_path.write_bytes(file.file.read())
    latest = (
        db.query(func.max(TenderFile.version))
        .filter(TenderFile.project_id == project_id, TenderFile.file_type == file_type)
        .scalar()
        or 0
    )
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
    _get_project(db, project_id)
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


# 章节标题：第X章/第X部分，及两类前附表
CHAPTER_RE = re.compile(r"^第[一二三四五六七八九十百\d]+(?:章|部分)[、.．:：\s]*\S+")
SPECIAL_CHAPTERS = ("投标人须知前附表", "评标办法前附表")


def _quality_path(file_path: str) -> Path:
    return Path(str(file_path) + ".quality.json")


def _write_quality(file_path: str, quality: dict) -> None:
    try:
        _quality_path(file_path).write_text(json.dumps(quality, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def _unwrap_imported_text(raw: str) -> tuple[int, str]:
    """兼容历史导入脚本把 {'page': N, 'text': '...'} 字典写成段落的 DOCX。"""
    text = raw.strip()
    if text.startswith("{") and "page" in text[:24] and "text" in text[:60]:
        try:
            import ast

            obj = ast.literal_eval(text)
            if isinstance(obj, dict) and isinstance(obj.get("text"), str):
                return int(obj.get("page") or 0), obj["text"]
        except (ValueError, SyntaxError, TypeError):
            pass
    return 0, raw


@router.post("/files/{file_id}/parse", response_model=ApiResponse)
def parse_tender_file(file_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    tender_file = db.get(TenderFile, file_id)
    if tender_file is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    suffix = Path(tender_file.file_path).suffix.lower()
    tender_file.parse_status = "parsing"
    db.commit()
    db.query(TenderChunk).filter(TenderChunk.file_id == file_id).delete()
    chunk_count, chars = 0, 0
    current_chapter = ""

    def add_line(line: str, page_no: int) -> None:
        nonlocal chunk_count, chars, current_chapter
        if CHAPTER_RE.match(line):
            current_chapter = line[:128]
        else:
            for special in SPECIAL_CHAPTERS:
                if line.startswith(special):
                    current_chapter = special
                    break
        db.add(TenderChunk(file_id=file_id, chapter=current_chapter, page_no=page_no, content=line[:2000]))
        chunk_count += 1
        chars += len(line)

    try:
        if suffix == ".docx":
            from docx import Document

            doc = Document(tender_file.file_path)
            para_count = 0
            for p in doc.paragraphs:
                raw = p.text.strip()
                if not raw:
                    continue
                page_no, text = _unwrap_imported_text(raw)
                for line in text.splitlines():
                    line = line.strip()
                    if line:
                        add_line(line, page_no)
                        para_count += 1
            table_count = 0
            for table in doc.tables:
                table_count += 1
                for row in table.rows:
                    cells = [c.text.strip() for c in row.cells if c.text.strip()]
                    if cells:
                        add_line(" | ".join(cells), 0)
            quality = {
                "file_type": "docx",
                "paragraphs": para_count,
                "tables": table_count,
                "chunks": chunk_count,
                "chars": chars,
                "note": "Word 无固定页码，chunk.page_no 统一为 0",
            }
        else:
            try:  # 新版 PyMuPDF 用 pymupdf，旧版用 fitz
                import pymupdf as fitz
            except ImportError:  # noqa: F401
                import fitz

            doc = fitz.open(tender_file.file_path)
            pages, text_pages, scanned_pages = 0, 0, 0
            for page in doc:
                pages += 1
                page_no = page.number + 1
                text = page.get_text()
                if len(text.strip()) >= 20:
                    text_pages += 1
                else:
                    scanned_pages += 1
                for raw_line in text.splitlines():
                    line = raw_line.strip()
                    if line:
                        add_line(line, page_no)
            doc.close()
            quality = {
                "file_type": "pdf",
                "pages": pages,
                "text_pages": text_pages,
                "scanned_pages": scanned_pages,
                "chunks": chunk_count,
                "chars": chars,
                "note": "scanned_pages>0 表示存在无文本层页面，建议 OCR",
            }
        tender_file.parse_status = "done"
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        tender_file.parse_status = "failed"
        db.commit()
        raise HTTPException(status_code=400, detail="文件文本提取失败，请确认格式（PDF/DOCX）")

    _write_quality(tender_file.file_path, quality)
    write_audit(db, user, "update", "tender_file", f"解析文件 {file_id}，chunk={chunk_count}")
    from app.integrations.n8n import push_event_async_safe

    push_event_async_safe(
        db,
        "parse.completed",
        {"file_id": file_id, "project_id": tender_file.project_id, "file_name": tender_file.file_name, "chunks": chunk_count},
    )
    return ApiResponse(data={"chunks": chunk_count, "quality": quality})


@router.get("/files/{file_id}/quality", response_model=ApiResponse)
def get_parse_quality(file_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    tender_file = db.get(TenderFile, file_id)
    if tender_file is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    path = _quality_path(tender_file.file_path)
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
    """返回招标文件原始 PDF（前端 PDF.js 定位预览用）。"""
    tender_file = db.get(TenderFile, file_id)
    if tender_file is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    path = Path(tender_file.file_path)
    if not path.exists():
        raise HTTPException(status_code=404, detail="文件已丢失")
    return FileResponse(path, media_type="application/pdf", filename=tender_file.file_name)


@router.get("/files/{file_id}/chunks", response_model=ApiResponse)
def list_chunks(file_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    chunks = db.query(TenderChunk).filter(TenderChunk.file_id == file_id).order_by(TenderChunk.id).all()
    return ApiResponse(
        data=[
            {"id": c.id, "chapter": c.chapter, "page_no": c.page_no, "content": c.content}
            for c in chunks
        ]
    )


# ---------- 2. 要求抽取（规则版） ----------
REQ_FEATURE_RE = re.compile(r"须|应|具备|持有|提供|不得|超过|不低于|不少于|至少|★|▲|密封|盖章|份数")
CATEGORY_RULES = [
    (r"资质|等级", "qualification"),
    (r"业绩|合同", "performance"),
    (r"财务|资本|利润", "finance"),
    (r"签|盖章|密封|份数", "formal"),
]
NUMERIC_RE = re.compile(r"(?:不低于|不少于|不超过|超过|至少)\s*(\d+)|(\d+)\s*(?:个|项|家|份|年)")
DOCUMENT_RE = re.compile(r"提供|证书|证明|复印件|执照")
STAR_RE = re.compile(r"★|▲")
STAR_INFERRED_RE = re.compile(r"实质性|否决|无效标|拒绝")


def _star_patterns(rules: dict | None) -> tuple[re.Pattern, re.Pattern]:
    """由 F16 配置生成星标匹配正则，配置缺失或非法时回退内置规则。"""
    try:
        direct = [str(k) for k in (rules or {}).get("direct_keywords") or [] if str(k)]
        inferred = [str(k) for k in (rules or {}).get("inferred_keywords") or [] if str(k)]
    except (AttributeError, TypeError):
        direct, inferred = [], []
    direct_re = re.compile("|".join(re.escape(k) for k in direct)) if direct else STAR_RE
    inferred_re = re.compile("|".join(re.escape(k) for k in inferred)) if inferred else STAR_INFERRED_RE
    return direct_re, inferred_re


def _classify_line(
    line: str,
    direct_re: re.Pattern = STAR_RE,
    inferred_re: re.Pattern = STAR_INFERRED_RE,
) -> tuple[str, str, str, str | None, float]:
    """对单行文本做分类，返回 (category, clause_nature, judge_type, judge_value, confidence)。"""
    category = "tech"
    for pattern, cat in CATEGORY_RULES:
        if re.search(pattern, line):
            category = cat
            break
    if direct_re.search(line):
        nature = "star"
    elif inferred_re.search(line):
        nature = "star_inferred"
    else:
        nature = "normal"

    judge_type, judge_value = "boolean", None
    num_match = NUMERIC_RE.search(line)
    if num_match:
        judge_type = "numeric"
        judge_value = num_match.group(1) or num_match.group(2)
    elif DOCUMENT_RE.search(line):
        judge_type = "document"

    confidence = 0.7
    if nature == "star":
        confidence += 0.1
    elif nature == "star_inferred":
        confidence += 0.05
    if category != "tech":
        confidence += 0.05
    return category, nature, judge_type, judge_value, round(min(confidence, 0.95), 2)


@router.post("/files/{file_id}/extract", response_model=ApiResponse)
def extract_requirements(file_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    tender_file = db.get(TenderFile, file_id)
    if tender_file is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    project_id = tender_file.project_id
    chunks = db.query(TenderChunk).filter(TenderChunk.file_id == file_id).order_by(TenderChunk.id).all()

    # 重新抽取：只清掉该文件的旧要求（保留其他文件），并失效依赖旧要求的检查结果
    db.query(CheckResult).filter(CheckResult.project_id == project_id).delete()
    db.query(RequirementItem).filter(
        RequirementItem.project_id == project_id, RequirementItem.file_id == file_id
    ).delete()

    seen_quotes: set[str] = set()
    # 编号在项目内延续，避免多文件条目的 R 编号重复
    seq = 0
    for (existing_no,) in db.query(RequirementItem.item_no).filter(
        RequirementItem.project_id == project_id
    ).all():
        digits = re.sub(r"\D", "", existing_no or "")
        if digits:
            seq = max(seq, int(digits))
    items: list[RequirementItem] = []
    mode = "rules"
    direct_re, inferred_re = _star_patterns(get_config_value(db, "star_rules"))

    # 1) LLM 优先抽取（配置了密钥才启用）
    llm_items = _llm_extract_requirements(chunks)
    if llm_items:
        mode = "llm+rules"
        for it in llm_items:
            content = it["content"]
            if content in seen_quotes:
                continue
            seen_quotes.add(content)
            seq += 1
            items.append(
                RequirementItem(
                    project_id=project_id,
                    file_id=file_id,
                    item_no=f"R{seq:03d}",
                    clause_nature=it["clause_nature"],
                    category=it["category"],
                    content=content,
                    source_page=it["source_page"],
                    source_quote=content,
                    judge_type=it["judge_type"],
                    judge_value=it["judge_value"],
                    confidence=0.9,
                )
            )

    # 2) 规则引擎兜底：补 LLM 漏抽的行（按内容包含去重）
    for chunk in chunks:
        line = chunk.content.strip()
        if not line or line in seen_quotes or line == chunk.chapter:
            continue
        if not REQ_FEATURE_RE.search(line):
            continue
        if any(line in s or s in line for s in seen_quotes):
            continue
        seen_quotes.add(line)
        seq += 1
        category, nature, judge_type, judge_value, confidence = _classify_line(line, direct_re, inferred_re)
        items.append(
            RequirementItem(
                project_id=project_id,
                file_id=file_id,
                item_no=f"R{seq:03d}",
                clause_nature=nature,
                category=category,
                content=line,
                source_page=chunk.page_no,
                source_quote=line,
                judge_type=judge_type,
                judge_value=judge_value,
                confidence=confidence,
            )
        )

    for item in items:
        db.add(item)
    db.commit()
    _sync_tender_chunks(db, project_id)  # 招标侧切片入向量库（失败静默）
    _sync_project_tasks(db, project_id)  # 生成"确认抽取要求"待办
    write_audit(db, user, "create", "requirement_item", f"抽取要求 {seq} 条（mode={mode}，文件 {file_id}）")
    return ApiResponse(data={"count": seq, "mode": mode})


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
    _get_project(db, project_id)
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
    _get_project(db, project_id)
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


# ---------- 3. 项目快评 ----------
CERT_LEVELS = ("特级", "一级", "二级", "三级", "甲级", "乙级")


def _match_cert(req_content: str, certs: list[CompanyCert]) -> CompanyCert | None:
    """资质要求与企业证书做包含匹配：优先等级词命中，其次泛“资质/证书”命中；过期证书不参与匹配。"""
    levels = [lv for lv in CERT_LEVELS if lv in req_content]
    today = date.today()
    for cert in certs:
        valid_until = _attr(cert, "valid_until")
        if isinstance(valid_until, str):
            # LangGraph state 中的证书是可序列化 dict，日期为 ISO 字符串
            try:
                valid_until = date.fromisoformat(valid_until[:10]) if valid_until else None
            except ValueError:
                valid_until = None
        if valid_until and valid_until < today:
            continue
        name = _attr(cert, "cert_name") or ""
        if levels and any(lv in name for lv in levels):
            return cert
        if not levels and ("资质" in req_content) and ("资质" in name or "证书" in name):
            return cert
    return None


def _risk_for_star_count(star_count: int, rules: dict | None) -> tuple[str, str, str]:
    """按 F16 风险规则返回 (等级key, 内部短标签, 说明)；规则非法时回退内置三级阈值。"""
    levels: list[tuple[int, str, str, str]] = []
    if isinstance(rules, dict):
        for key, spec in rules.items():
            if not isinstance(spec, dict):
                continue
            try:
                min_count = int(spec.get("min_star_count", 0))
            except (TypeError, ValueError):
                min_count = 0
            levels.append((min_count, str(key), str(spec.get("label") or key), str(spec.get("note") or "")))
    if not levels:
        levels = [
            (3, "high", "高风险", "实质性（★）条款较多，任何一条不满足即废标"),
            (1, "medium", "中风险", "存在实质性条款，须逐条核对"),
            (0, "low", "低风险", "未发现★条款，按普通要求逐项响应即可"),
        ]
    levels.sort(key=lambda x: -x[0])
    for min_count, key, label, note in levels:
        if star_count >= min_count:
            return key, label, note
    key, label, note = levels[-1][1], levels[-1][2], levels[-1][3]
    return key, label, note


@router.get("/projects/{project_id}/quick-review", response_model=ApiResponse)
def quick_review(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    project = _get_project(db, project_id)
    requirements = db.query(RequirementItem).filter(RequirementItem.project_id == project_id).all()
    certs = db.query(CompanyCert).all()
    cat_counts = Counter(r.category for r in requirements)
    star_count = sum(1 for r in requirements if r.clause_nature in ("star", "star_inferred"))

    matched, unmatched = [], []
    for req in requirements:
        if req.category != "qualification":
            continue
        cert = _match_cert(req.content, certs)
        (matched if cert else unmatched).append({"id": req.id, "content": req.content[:80]})

    risk_key, risk_label, risk_note = _risk_for_star_count(star_count, get_config_value(db, "risk_rules"))
    risk_level = {"high": "高", "medium": "中", "low": "低"}.get(risk_key, risk_key)

    suggestions = [f"共抽取要求 {len(requirements)} 项，其中实质性条款 {star_count} 项，风险等级：{risk_label}。{risk_note}。"]
    if unmatched:
        suggestions.append(f"有 {len(unmatched)} 项资质要求未匹配到企业证书，请补充资料或人工复核。")
    if cat_counts.get("performance"):
        suggestions.append(f"业绩类要求 {cat_counts['performance']} 项，请核对业绩库数量与合同金额是否达标。")
    suggestions.append("建议先执行符合性自查（check/run），再处理未通过项。")

    # AI 投/不投建议：基于风险等级与资质缺口，给出可解释结论
    qual_total = cat_counts.get("qualification", 0)
    gap_ratio = (len(unmatched) / qual_total) if qual_total else 0.0
    if not requirements:
        advice_key, advice_label, advice_reason = "caution", "谨慎", "尚未抽取到可核验要求，无法判断门槛，请先解析招标文件"
    elif risk_key == "high" and gap_ratio >= 0.5:
        advice_key, advice_label = "avoid", "不建议"
        advice_reason = f"实质性条款 {star_count} 项且资质缺口 {len(unmatched)}/{qual_total}，废标风险高，建议联合体或放弃"
    elif risk_key == "high" or gap_ratio > 0 or len(unmatched) > 0:
        advice_key, advice_label = "caution", "谨慎"
        reasons = []
        if risk_key == "high":
            reasons.append(f"含 {star_count} 项实质性条款")
        if unmatched:
            reasons.append(f"{len(unmatched)} 项资质要求未匹配到证书")
        advice_reason = "；".join(reasons) + "，补齐材料或澄清后再决定"
    else:
        advice_key, advice_label, advice_reason = "recommend", "建议投", "未发现实质性条款与资质缺口，可按正常流程推进"

    core_thresholds = [
        {"category": r.category, "content": r.content[:120], "clause_nature": r.clause_nature}
        for r in requirements
        if r.category in ("qualification", "performance", "finance")
    ][:20]

    return ApiResponse(
        data={
            "project_brief": {
                "name": project.name,
                "tenderer": project.tenderer,
                "region": project.region,
                "industry": project.industry,
                "budget": project.budget,
                "submit_deadline": project.submit_deadline.isoformat() if project.submit_deadline else None,
            },
            "total_requirements": len(requirements),
            "star_count": star_count,
            "category_counts": dict(cat_counts),
            "core_thresholds": core_thresholds,
            "company_match": {"matched": matched, "unmatched": unmatched},
            "risk_level": risk_level,
            "risk_key": risk_key,
            "risk_label": risk_label,
            "ai_advice": {"key": advice_key, "label": advice_label, "reason": advice_reason},
            "suggestion": " ".join(suggestions),
        }
    )


# ---------- 4. 企业资料库 ----------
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
    certs = db.query(CompanyCert).order_by(CompanyCert.id.desc()).all()
    return ApiResponse(
        data=[
            {
                "id": c.id,
                "cert_name": c.cert_name,
                "cert_level": c.cert_level,
                "valid_until": c.valid_until,
                "file_path": c.file_path,
                "remark": c.remark,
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
    saved.write_bytes(file.file.read())
    try:
        text = ocr_image(str(saved))
    except OcrUnavailable as exc:
        raise HTTPException(status_code=503, detail=f"{exc}；请改为手工录入证书")
    write_audit(db, user, "run", "company_cert", f"证书 OCR 识别 {file.filename}")
    return ApiResponse(data={"file_path": str(saved), **parse_cert_fields(text)})


@router.post("/company/certs", response_model=ApiResponse)
def create_cert(body: CertIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    cert = CompanyCert(**body.model_dump())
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
    db.delete(cert)
    db.commit()
    from app.rag import delete_ids

    delete_ids("company", [f"cert-{cert_id}"])
    write_audit(db, user, "delete", "company_cert", f"删除资质 {cert_id}")
    return ApiResponse(data={"id": cert_id})


@router.get("/company/performances", response_model=ApiResponse)
def list_performances(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.query(CompanyPerformance).order_by(CompanyPerformance.id.desc()).all()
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
            }
            for p in rows
        ]
    )


@router.post("/company/performances", response_model=ApiResponse)
def create_performance(body: PerformanceIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = CompanyPerformance(**body.model_dump())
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
    db.delete(row)
    db.commit()
    from app.rag import delete_ids

    delete_ids("company", [f"performance-{performance_id}"])
    write_audit(db, user, "delete", "company_performance", f"删除业绩 {performance_id}")
    return ApiResponse(data={"id": performance_id})


# ---------- 5. 符合性自查 ----------
def _judge_requirement(
    req: RequirementItem,
    certs: list[CompanyCert],
    performances: list[CompanyPerformance],
    db: Session | None = None,
    precheck_names: set[str] | None = None,
) -> tuple[str, str, str, str]:
    """单条要求判定，返回 (verdict, judge_path, reason, company_evidence)。"""
    category = req.category
    threshold = int(req.judge_value) if (req.judge_value or "").isdigit() else 0

    if req.judge_type == "numeric":
        if threshold <= 0:
            return "insufficient", "calc", "要求中的数值阈值无法解析，请人工判定", ""
        if category == "performance":
            count = len(performances)
            evidence = f"企业业绩库共 {count} 条业绩（要求不少于 {threshold} 个）"
            if count >= threshold:
                return "pass", "calc", f"业绩数量 {count} 满足不少于 {threshold} 的要求", evidence
            if count > 0:
                return "partial", "calc", f"业绩数量 {count} 不足 {threshold}，需补充业绩或争取澄清", evidence
            return "fail", "calc", "企业业绩库为空，无法满足业绩数量要求", evidence
        if category == "qualification":
            cert = _match_cert(req.content, certs)
            if cert:
                return "pass", "calc", "资质证书匹配", _attr(cert, "cert_name")
            return "insufficient", "calc", "资质数量要求暂无法自动比对，请人工判定", ""
        return "insufficient", "calc", f"{category} 类数值要求暂无自动比对资料，请人工判定", ""

    if category == "qualification":
        if not certs:
            return "insufficient", "calc", "企业资质库为空，请先录入资质证书", ""
        cert = _match_cert(req.content, certs)
        if cert:
            return "pass", "calc", "资质证书匹配", _attr(cert, "cert_name")
        return "fail", "calc", "资质库中未找到匹配等级/名称的证书", "; ".join(str(_attr(c, "cert_name")) for c in certs[:5])

    if category == "performance":
        if not performances:
            return "insufficient", "rag", "企业业绩库为空，请先录入业绩", ""
        hit = [
            _attr(p, "project_name")
            for p in performances
            if any(w and w in str(_attr(p, "project_name")) for w in re.findall(r"[\u4e00-\u9fa5]{2,6}", req.content))
        ]
        evidence = "; ".join(hit[:3]) if hit else "; ".join(str(_attr(p, "project_name")) for p in performances[:3])
        return "pass", "calc", "存在可对应的企业业绩", evidence

    if category == "formal":
        name = f"响应：{req.content[:60]}"
        exists = (
            db.query(PrecheckItem)
            .filter(PrecheckItem.project_id == req.project_id, PrecheckItem.item_name == name)
            .first()
            if db is not None
            else name in (precheck_names or set())
        )
        if not exists:
            if db is not None:
                db.add(PrecheckItem(project_id=req.project_id, item_name=name, auto_check=True, auto_result="unknown"))
                db.commit()
            return "insufficient", "rag", "形式要求已生成废标检查项，请在废标清单中人工核对", ""
        return "insufficient", "rag", "形式要求已生成废标检查项，请在废标清单中人工核对", ""

    # RAG 路径：企业材料向量库语义检索（tech 等无精确规则可走的类别）
    from app.rag import query as rag_query

    hits = rag_query("company", req.content, n=3, min_similarity=0.35)
    if hits:
        names = "；".join(f"{h['metadata'].get('kind', '材料')}：{h['document'][:40]}" for h in hits[:2])
        return "partial", "rag", f"企业资料库语义匹配到相关材料（相似度 {hits[0]['similarity']:.2f}），建议人工确认", names
    return "insufficient", "rag", "暂无自动判定规则，且企业资料库未匹配到相关材料，需人工或 LLM 辅助判定", ""


CHECK_PROMPT = """你是招投标符合性审查专家。对照"企业资料"，逐条判定每项投标要求是否满足。
verdict 只能取：pass（资料明确满足）/ partial（部分满足或有差距）/ fail（明确不满足）/ insufficient（资料不足以判定）。
reason 用80字内说明判定依据；company_evidence 只能引用【企业资料】清单中实际出现的材料名称，没有则空字符串。
判定纪律（必须遵守）：
1. 只依据【企业资料】判定，禁止臆测资料的存在或内容；
2. 要求涉及的材料在【企业资料】中不存在时，一律判 insufficient，不得判 partial 或 pass；
3. 材料存在但关键信息缺失（如有效期、金额、编号）时判 partial，并在 reason 说明缺什么；
4. 形式类要求（签字盖章/密封/份数）判定为 insufficient 并在 reason 提示需递交前人工核对。
只输出JSON数组，不要解释或代码块：
[{"content": "要求原文前20字", "verdict": "...", "reason": "...", "company_evidence": "..."}]"""


def _attr(obj, name, default=""):
    """兼容 ORM 对象与 dict/Proxy。"""
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _llm_check_verdicts(
    requirements: list[RequirementItem],
    certs: list[CompanyCert],
    performances: list[CompanyPerformance],
    staff_certs: list | None = None,
    profile: dict | None = None,
) -> dict[int, dict]:
    """批量 LLM 判定，返回 {requirement_id: {verdict, reason, company_evidence}}；失败返回空 dict。"""
    if not settings.LLM_API_KEY:
        return {}
    cert_lines = [
        f"- {_attr(c, 'cert_name')}（{_attr(c, 'cert_level')}，有效期至{_attr(c, 'valid_until') or '未知'}）" for c in certs
    ] or ["-（空）"]
    perf_lines = [
        f"- {_attr(p, 'project_name')}（合同额{_attr(p, 'contract_amount') or '未知'}，签订{_attr(p, 'sign_date') or '未知'}，"
        f"{'已验收' if _attr(p, 'acceptance') else '未验收'}）"
        for p in performances
    ] or ["-（空）"]
    staff_lines = [
        f"- {_attr(s, 'staff_name')}：{_attr(s, 'cert_name')}（证书号 {_attr(s, 'cert_no') or '未知'}，"
        f"有效期至{_attr(s, 'valid_until') or '未知'}）"
        for s in (staff_certs or [])
    ] or ["-（空）"]
    profile_lines = []
    if profile:
        profile_lines = [
            f"- 企业名称：{profile.get('company_name') or '未填写'}",
            f"- 注册资本：{profile.get('registered_capital') or '未填写'}",
            f"- 上年营业收入：{profile.get('revenue_last_year') or '未填写'}",
            f"- 总资产：{profile.get('total_assets') or '未填写'}",
            f"- 员工人数：{profile.get('employees') or 0}",
            f"- 银行资信：{profile.get('bank_credit') or '未填写'}",
        ]
    req_lines = [f"{i+1}. {r.content[:120]}" for i, r in enumerate(requirements)]
    prompt = (
        f"{CHECK_PROMPT}\n\n【企业资料-资质证书】\n" + "\n".join(cert_lines)
        + "\n【企业资料-人员证书】\n" + "\n".join(staff_lines)
        + "\n【企业资料-基本信息/财务】\n" + ("\n".join(profile_lines) if profile_lines else "-（空）")
        + "\n【企业资料-业绩】\n" + "\n".join(perf_lines)
        + "\n【投标要求】\n" + "\n".join(req_lines)
    )
    raw = _llm_chat(prompt, timeout=180.0, scene="judge")
    if not raw:
        return {}
    start, end = raw.find("["), raw.rfind("]")
    if start < 0 or end <= start:
        return {}
    try:
        import json

        arr = json.loads(raw[start : end + 1])
    except (ValueError, TypeError):
        return {}
    valid_verdicts = {"pass", "partial", "fail", "insufficient"}
    out: dict[int, dict] = {}
    for it in arr if isinstance(arr, list) else []:
        if not isinstance(it, dict):
            continue
        verdict = it.get("verdict")
        content_key = str(it.get("content", "")).strip()
        if verdict not in valid_verdicts or not content_key:
            continue
        # 按"要求原文前20字"匹配回 requirement
        for r in requirements:
            if r.content[:20] == content_key or content_key in r.content[:40]:
                out[r.id] = {
                    "verdict": verdict,
                    "reason": str(it.get("reason", ""))[:200],
                    "company_evidence": str(it.get("company_evidence", ""))[:300],
                }
                break
    return out


class CheckRunBody(BaseModel):
    require_confirmation: bool = False
    require_signoff: bool = False


@router.post("/projects/{project_id}/check/run", response_model=ApiResponse)
def run_check(
    project_id: int,
    body: CheckRunBody | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """LangGraph 流水线执行符合性自查；异常时回退同步规则引擎。"""
    _get_project(db, project_id)
    if not db.query(RequirementItem).filter(RequirementItem.project_id == project_id).count():
        raise HTTPException(status_code=400, detail="该项目尚无抽取的要求，请先上传并解析招标文件")

    require_confirmation = bool(body and body.require_confirmation)
    require_signoff = bool(body and body.require_signoff)
    try:
        from app.graph.check_pipeline import build_check_graph, create_check_thread

        graph = build_check_graph(db, user.id)
        result = graph.invoke(
            {
                "project_id": project_id,
                "user_id": user.id,
                "require_confirmation": require_confirmation,
                "require_signoff": require_signoff,
            },
            config={"configurable": {"thread_id": create_check_thread(project_id)}},
        )
        if result.get("__interrupt__"):
            payload = result["__interrupt__"][0].value or {}
            if payload.get("pending_items"):
                return ApiResponse(
                    data={
                        "interrupted": True,
                        "stage": "confirm",
                        "mode": result.get("mode", "rules"),
                        "pending_items": payload["pending_items"],
                    }
                )
            return ApiResponse(data={"interrupted": True, "stage": "signoff", **payload})
        summary = result["summary"]
        _notify_check_done(db, project_id, user.id, summary)
        return ApiResponse(data={**summary, "mode": result.get("mode", "rules")})
    except Exception as exc:  # noqa: BLE001 图执行失败回退同步引擎
        logger.warning(f"LangGraph 执行失败，回退同步引擎: {exc}")
        from app.graph import progress

        progress.fail(project_id, str(exc))
        return _run_check_sync(project_id, user, db)


def _notify_check_done(db: Session, project_id: int, user_id: int, summary: dict) -> None:
    """自查完成：站内通知 + n8n 事件（失败静默）。"""
    from app.api.notify import push_notice
    from app.integrations.n8n import push_event_async_safe
    from app.models.tender import TenderProject

    project = db.get(TenderProject, project_id)
    bad = summary.get("fail", 0) + summary.get("insufficient", 0)
    push_notice(
        db,
        user_id,
        f"符合性自查完成：{project.name if project else project_id}",
        f"共 {summary.get('total', 0)} 项要求，符合 {summary.get('pass', 0)}、部分 {summary.get('partial', 0)}、"
        f"不符合 {summary.get('fail', 0)}、证据不足 {summary.get('insufficient', 0)}；需处理 {bad} 项。",
        "warning" if bad else "info",
    )
    push_event_async_safe(
        db,
        "check.completed",
        {"project_id": project_id, "project_name": project.name if project else "", "summary": summary},
    )


def _run_check_sync(project_id: int, user: User, db: Session):
    """同步规则引擎（LangGraph 不可用时的兜底，也是无 langgraph 依赖时的执行路径）。"""
    from app.models.bidding import CompanyProfile, CompanyStaffCert

    requirements = db.query(RequirementItem).filter(RequirementItem.project_id == project_id).all()
    from app.graph import progress

    progress.start(project_id, len(requirements))
    certs = db.query(CompanyCert).all()
    performances = db.query(CompanyPerformance).all()
    staff_certs = db.query(CompanyStaffCert).all()
    profile_row = db.query(CompanyProfile).order_by(CompanyProfile.id).first()
    profile = (
        {
            "company_name": profile_row.company_name,
            "registered_capital": profile_row.registered_capital,
            "revenue_last_year": profile_row.revenue_last_year,
            "total_assets": profile_row.total_assets,
            "employees": profile_row.employees,
            "bank_credit": profile_row.bank_credit,
        }
        if profile_row
        else None
    )

    db.query(CheckResult).filter(CheckResult.project_id == project_id).delete()
    summary = {"total": 0, "pass": 0, "partial": 0, "fail": 0, "insufficient": 0}

    llm_targets = [r for r in requirements if r.category != "formal"]
    llm_verdicts = _llm_check_verdicts(llm_targets, certs, performances, staff_certs, profile)
    mode = "llm+rules" if llm_verdicts else "rules"

    # 引用校验语料（与 LangGraph verify 节点一致）
    from app.graph.check_pipeline import verify_citation
    from app.models.bidding import TenderChunk
    from app.models.tender import TenderFile

    file_ids = [f.id for f in db.query(TenderFile).filter(TenderFile.project_id == project_id).all()]
    tender_text = (
        "\n".join(c.content for c in db.query(TenderChunk).filter(TenderChunk.file_id.in_(file_ids)).all())
        if file_ids
        else ""
    )
    company_corpus = (
        [f"{c.cert_name} {c.cert_level or ''}" for c in certs]
        + [f"{s.staff_name} {s.cert_name}" for s in staff_certs]
        + [p.project_name for p in performances]
    )
    verify_warnings = 0

    for req in requirements:
        if req.category != "formal" and req.id in llm_verdicts:
            v = llm_verdicts[req.id]
            verdict, judge_path = v["verdict"], "llm"
            reason, evidence = v["reason"], v["company_evidence"]
        else:
            verdict, judge_path, reason, evidence = _judge_requirement(req, certs, performances, db)
        row = verify_citation(
            {"verdict": verdict, "reason": reason, "tender_quote": req.source_quote, "company_evidence": evidence},
            tender_text,
            company_corpus,
        )
        verify_warnings += 1 if "missing" in row["verify"].values() else 0
        db.add(
            CheckResult(
                project_id=project_id,
                requirement_id=req.id,
                verdict=verdict,
                judge_path=judge_path,
                reason=row["reason"],
                tender_quote=row["tender_quote"],
                company_evidence=row["company_evidence"],
            )
        )
        summary["total"] += 1
        summary[verdict] += 1
        progress.item_done(project_id, verdict)
    db.commit()
    summary["verify_warnings"] = verify_warnings
    progress.finish(project_id, summary)
    _sync_project_tasks(db, project_id)
    write_audit(db, user, "run", "check_result", f"项目 {project_id} 符合性自查（{mode}）：{summary}")
    _notify_check_done(db, project_id, user.id, summary)
    return ApiResponse(data={**summary, "mode": mode})


class CheckResumeBody(BaseModel):
    decisions: dict = Field(default_factory=dict)


@router.post("/projects/{project_id}/check/resume", response_model=ApiResponse)
def resume_check(
    project_id: int,
    body: CheckResumeBody,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """人工裁决/签发后恢复被 interrupt 的自查图：decisions = {requirement_id: {verdict, reason}} 或 {"action":"sign"}。"""
    from langgraph.types import Command

    from app.graph.check_pipeline import build_check_graph, get_thread

    graph = build_check_graph(db, user.id)
    result = graph.invoke(
        Command(resume=body.decisions),
        config={"configurable": {"thread_id": get_thread(project_id)}},
    )
    if result.get("__interrupt__"):
        payload = result["__interrupt__"][0].value or {}
        if payload.get("pending_items"):
            return ApiResponse(data={"interrupted": True, "stage": "confirm", "pending_items": payload["pending_items"]})
        return ApiResponse(data={"interrupted": True, "stage": "signoff", **payload})
    if result.get("summary"):
        from app.graph import progress as progress_state

        progress_state.finish(project_id, result["summary"])
        _notify_check_done(db, project_id, user.id, result["summary"])
    return ApiResponse(
        data={
            **(result.get("summary") or {}),
            "mode": result.get("mode", "rules"),
            "resumed": True,
            "signed": bool(result.get("signed")),
            "report_version": result.get("report_version"),
        }
    )


LAW_CATEGORY_KEYWORDS = {
    "qualification": ["资格", "资质", "许可证"],
    "performance": ["业绩", "履约", "类似项目"],
    "finance": ["财务", "保证金", "资金"],
    "formal": ["投标文件", "签章", "密封", "份数"],
    "tech": ["技术", "参数", "标准"],
    "service": ["服务", "售后", "响应"],
    "price": ["报价", "价格", "最高限价"],
    "score": ["评标", "评分", "中标", "报价"],
}


_LAW_RAG_CACHE: dict[str, str] = {}


def _rag_law_text(category: str, content: str) -> str:
    """法规库语义检索（失败或无命中返回空串，回退关键词匹配）。"""
    key = f"{category}|{(content or '')[:40]}"
    if key in _LAW_RAG_CACHE:
        return _LAW_RAG_CACHE[key]
    text = ""
    try:
        from app.rag import query as rag_query

        hits = rag_query("law", content or category, n=1, min_similarity=0.25)
        if hits:
            hit = hits[0]
            meta = hit.get("metadata") or {}
            name = str(meta.get("law_name") or "").strip()
            article = str(meta.get("article_no") or "").strip()
            body = str(hit.get("document") or "").strip()
            if body:
                text = f"{name}{article}：{body[:120]}"
    except Exception:  # noqa: BLE001 RAG 不可用时静默回退
        text = ""
    _LAW_RAG_CACHE[key] = text
    return text


def _select_law_text(laws: list[dict], category: str, content: str) -> str:
    """为单条要求匹配最相关法规：优先法规 RAG 检索，失败回退关键词打分。"""
    rag_text = _rag_law_text(category, content)
    if rag_text:
        return rag_text
    if not laws:
        return ""
    words = list(LAW_CATEGORY_KEYWORDS.get(category, []))
    words += [w for w in re.findall(r"[\u4e00-\u9fa5]{2,6}", content or "")[:8] if w not in words]
    best, best_score = None, 0
    for law in laws:
        text = f"{law.get('law_name', '')}{law.get('content', '')}"
        score = sum(1 for word in words if word in text)
        if score > best_score:
            best, best_score = law, score
    if best is None:
        return ""
    return f"{best.get('law_name', '')}{best.get('article_no', '')}：{str(best.get('content', ''))[:120]}"


def _pick_law(db: Session, category: str, content: str) -> str:
    laws = [
        {"law_name": law.law_name, "article_no": law.article_no, "content": law.content}
        for law in db.query(LawDoc).all()
    ]
    return _select_law_text(laws, category, content)


@router.get("/projects/{project_id}/check/pending", response_model=ApiResponse)
def check_pending(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """读取 interrupt 中待人工裁决的条目（用于关闭弹窗或刷新页面后继续处理）。"""
    _get_project(db, project_id)
    try:
        from app.graph.check_pipeline import build_check_graph, get_thread

        graph = build_check_graph(db, user.id)
        snapshot = graph.get_state({"configurable": {"thread_id": get_thread(project_id)}})
        if "confirm" not in (snapshot.next or ()):
            return ApiResponse(data={"active": False, "pending_items": []})
        pending = [
            {
                "requirement_id": r.get("requirement_id"),
                "item_no": r.get("item_no", ""),
                "tender_quote": r.get("tender_quote", ""),
                "reason": r.get("reason", ""),
            }
            for r in (snapshot.values.get("judged") or [])
            if r.get("verdict") == "insufficient"
        ]
        return ApiResponse(data={"active": bool(pending), "pending_items": pending})
    except Exception:  # noqa: BLE001 无中断/进程重启后状态失效
        return ApiResponse(data={"active": False, "pending_items": []})


@router.get("/projects/{project_id}/check/progress", response_model=ApiResponse)
def check_progress(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """自查流水线实时进度（前端轮询）。"""
    _get_project(db, project_id)
    from app.graph import progress

    return ApiResponse(data=progress.snapshot(project_id))


@router.get("/projects/{project_id}/check/report", response_model=ApiResponse)
def check_report(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _get_project(db, project_id)
    results = db.query(CheckResult).filter(CheckResult.project_id == project_id).order_by(CheckResult.id).all()
    summary = {"total": 0, "pass": 0, "partial": 0, "fail": 0, "insufficient": 0}
    items = []
    file_names = {
        f.id: f.file_name
        for f in db.query(TenderFile).filter(TenderFile.project_id == project_id).all()
    }
    for r in results:
        summary["total"] += 1
        summary[r.verdict] = summary.get(r.verdict, 0) + 1
        req = db.get(RequirementItem, r.requirement_id)
        items.append(
            {
                "id": r.id,
                "requirement_id": r.requirement_id,
                "item_no": req.item_no if req else "",
                "category": req.category if req else "",
                "verdict": r.verdict,
                "judge_path": r.judge_path,
                "reason": r.reason,
                "tender_quote": r.tender_quote,
                "company_evidence": r.company_evidence,
                "human_confirmed": r.human_confirmed,
                "file_id": req.file_id if req else None,
                "file_name": file_names.get(req.file_id) if req else "",
                "source_page": req.source_page if req else None,
            }
        )
    # 法条引用：优先用落库结果，老数据按类别与条款内容重新匹配
    law_cache: dict[tuple[str, str], str] = {}
    row_map = {r.id: r for r in results}
    first_citation = ""
    cited = bilateral = 0
    for item in items:
        row = row_map.get(item["id"])
        citation = row.law_citation if row and row.law_citation else ""
        if not citation:
            # 仅老数据缺法条时才回退实时匹配，避免每次打开报告重复走 RAG
            key = (item["category"], (item["tender_quote"] or "")[:20])
            if key not in law_cache:
                law_cache[key] = _pick_law(db, item["category"], item["tender_quote"] or "")
            citation = law_cache[key]
        item["law_citation"] = citation
        item["citation_ok"] = bool(row.citation_ok) if row else False
        if item["law_citation"]:
            cited += 1
        if item["citation_ok"]:
            bilateral += 1
        if not first_citation and item["law_citation"]:
            first_citation = item["law_citation"]
    total = len(items)
    report = (
        db.query(CheckReport)
        .filter(CheckReport.project_id == project_id)
        .order_by(CheckReport.version.desc())
        .first()
    )
    return ApiResponse(
        data={
            "summary": summary,
            "law_citation": first_citation,
            "citation_stats": {
                "total": total,
                "law_cited": cited,
                "law_rate": round(cited / total, 4) if total else 0.0,
                "bilateral_ok": bilateral,
                "bilateral_rate": round(bilateral / total, 4) if total else 0.0,
            },
            "signed": (
                {
                    "version": report.version,
                    "signed_by": report.signed_by,
                    "signed_at": report.signed_at.isoformat() if report.signed_at else None,
                    "model_name": report.model_name,
                    "note": report.note,
                }
                if report
                else None
            ),
            "items": items,
        }
    )


class CheckResultPatch(BaseModel):
    verdict: str = Field(pattern="^(pass|partial|fail|insufficient)$")


@router.patch("/check/results/{result_id}", response_model=ApiResponse)
def patch_check_result(
    result_id: int,
    body: CheckResultPatch,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    result = db.get(CheckResult, result_id)
    if result is None:
        raise HTTPException(status_code=404, detail="检查结果不存在")
    result.verdict = body.verdict
    result.judge_path = "human"
    result.human_confirmed = True
    db.commit()
    write_audit(db, user, "update", "check_result", f"人工裁决检查结果 {result_id} -> {body.verdict}")
    return ApiResponse(data={"id": result.id, "verdict": result.verdict, "human_confirmed": True})


class CheckSignIn(BaseModel):
    note: str = Field(default="", max_length=255)


@router.post("/projects/{project_id}/check/sign", response_model=ApiResponse)
def sign_check_report(
    project_id: int,
    body: CheckSignIn | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """人工确认签发自查报告（PRD F6）：固化逐条结论、引用与模型标识。"""
    _get_project(db, project_id)
    rows = db.query(CheckResult).filter(CheckResult.project_id == project_id).order_by(CheckResult.id).all()
    if not rows:
        raise HTTPException(status_code=400, detail="暂无自查结果，请先运行 check/run")
    summary = {"total": 0, "pass": 0, "partial": 0, "fail": 0, "insufficient": 0}
    for r in rows:
        summary["total"] += 1
        summary[r.verdict] = summary.get(r.verdict, 0) + 1
    latest = (
        db.query(CheckReport)
        .filter(CheckReport.project_id == project_id)
        .order_by(CheckReport.version.desc())
        .first()
    )
    version = (latest.version + 1) if latest else 1
    report = CheckReport(
        project_id=project_id,
        version=version,
        signed_by=user.username,
        model_name="gateway" if settings.LLM_API_KEY else "rules",
        summary_json=json.dumps(summary, ensure_ascii=False),
        results_json=json.dumps(
            [
                {
                    "requirement_id": r.requirement_id,
                    "verdict": r.verdict,
                    "judge_path": r.judge_path,
                    "law_citation": r.law_citation,
                    "citation_ok": bool(r.citation_ok),
                }
                for r in rows
            ],
            ensure_ascii=False,
        ),
        note=(body.note if body else "")[:255],
    )
    db.add(report)
    db.commit()
    write_audit(db, user, "sign", "check_report", f"项目 {project_id} 签发自查报告 v{version}")
    return ApiResponse(
        data={
            "id": report.id,
            "version": version,
            "signed_by": report.signed_by,
            "model_name": report.model_name,
            "summary": summary,
        }
    )


# ---------- 6. 评分测算 ----------
class ScoreItemIn(BaseModel):
    item_name: str = Field(min_length=1, max_length=128)
    max_score: float = Field(ge=0)
    score_type: str = Field(default="objective", pattern="^(objective|subjective)$")
    rule_json: str = Field(default="{}", max_length=2000)
    score_type_extra: str | None = Field(default=None, max_length=255)


class ScoreModelIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    items: list[ScoreItemIn] = Field(min_length=1)


@router.put("/projects/{project_id}/score-model", response_model=ApiResponse)
def put_score_model(
    project_id: int,
    body: ScoreModelIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _get_project(db, project_id)
    old = db.query(ScoreModel).filter(ScoreModel.project_id == project_id).first()
    if old is not None:
        db.delete(old)  # items 级联删除
        db.commit()
    model = ScoreModel(project_id=project_id, name=body.name)
    db.add(model)
    db.flush()
    for item in body.items:
        db.add(
            ScoreItem(
                score_model_id=model.id,
                item_name=item.item_name,
                max_score=item.max_score,
                score_type=item.score_type,
                rule_json=item.rule_json,
                score_type_extra=item.score_type_extra,
            )
        )
    db.commit()
    write_audit(db, user, "update", "score_model", f"保存项目 {project_id} 评分模型（{len(body.items)} 项）")
    return ApiResponse(data={"id": model.id, "items": len(body.items)})


def _estimate_subjective(item: ScoreItem, db: Session) -> tuple[float, float, str]:
    """主观分 LLM 预估 + RAG 匹配度回退，返回 (比例下界, 比例上界, 说明)，比例∈[0,1]。

    - LLM 可用：基于企业材料摘要预估区间 + 归因解释；
    - 回退：企业侧向量库语义匹配度 → base_ratio = 0.5 + 0.5*top_sim（无命中 0.3）。
    """
    from app.rag import query as rag_query

    extra = (item.score_type_extra or "").strip()
    query_text = f"{item.item_name} {extra} 评分标准：我方应满足的能力与材料"
    hits = rag_query("company", query_text, n=3, min_similarity=0.35)
    fallback_ratio = round(0.5 + 0.5 * hits[0]["similarity"], 2) if hits else 0.3
    materials = "\n".join(f"- {h['document'][:60]}" for h in hits) or "-（企业资料库无相关材料）"

    if settings.LLM_API_KEY:
        prompt = (
            "你是评标专家。根据【企业资料】评估主观评分项的预期得分比例（0-1 小数区间）。\n"
            '只输出JSON：{"est_min": 0.0, "est_max": 1.0, "reason": "60字内归因"}\n'
            f"【评分项】{item.item_name}（满分 {item.max_score:g}）{('评分标准：' + extra) if extra else ''}\n"
            f"【企业资料】\n{materials}"
        )
        raw = _llm_chat(prompt, timeout=60.0, scene="score")
        if raw:
            start, end = raw.find("{"), raw.rfind("}")
            if 0 <= start < end:
                try:
                    obj = json.loads(raw[start : end + 1])
                    lo = min(max(float(obj.get("est_min", fallback_ratio)), 0.0), 1.0)
                    hi = min(max(float(obj.get("est_max", fallback_ratio)), lo), 1.0)
                    reason = str(obj.get("reason", ""))[:80]
                    return lo, hi, f"LLM 预估归因：{reason}" if reason else "LLM 预估"
                except (ValueError, TypeError):
                    pass
    ratio = fallback_ratio
    note = (
        f"企业资料库语义匹配度 {hits[0]['similarity']:.2f}（命中 {len(hits)} 条材料）"
        if hits
        else "企业资料库未匹配到相关材料，按低分预估"
    )
    return round(ratio * 0.85, 2), ratio, f"规则预估（RAG）：{note}"


def _parse_amount_wan(text: str | None) -> float:
    """把“5000万元 / 1.2亿元 / 5000000元”等表述统一换算为万元。"""
    if not text:
        return 0.0
    cleaned = str(text).replace(",", "").replace("，", "").replace(" ", "")
    match = re.search(r"(\d+(?:\.\d+)?)\s*(亿元|亿|万元|万|元)?", cleaned)
    if not match:
        return 0.0
    value = float(match.group(1))
    unit = match.group(2) or ""
    if unit in ("亿元", "亿"):
        return value * 10000
    if unit in ("万元", "万"):
        return value
    if unit == "元":
        return value / 10000
    return value


CERT_LEVEL_RANK = {level: idx for idx, level in enumerate(CERT_LEVELS)}


def _score_context(db: Session) -> dict:
    """评分测算所需的企业资料上下文（证书/业绩/财务/人员）。"""
    certs = db.query(CompanyCert).all()
    performances = db.query(CompanyPerformance).all()
    profile = db.query(CompanyProfile).order_by(CompanyProfile.id).first()
    today = date.today()
    valid_levels = [
        c.cert_level for c in certs if not c.valid_until or c.valid_until >= today
    ]
    return {
        "cert_count": len(certs),
        "perf_count": len(performances),
        "staff_cert_count": db.query(CompanyStaffCert).count(),
        "cert_levels": valid_levels,
        "perf_amounts": [_parse_amount_wan(p.contract_amount) for p in performances],
        "registered_capital": _parse_amount_wan(profile.registered_capital if profile else ""),
        "revenue": _parse_amount_wan(profile.revenue_last_year if profile else ""),
        "total_assets": _parse_amount_wan(profile.total_assets if profile else ""),
    }


def _calc_score_item(item: ScoreItem, ctx: dict) -> tuple[float, float, str]:
    """客观评分项计分，返回 (得分, 失分, 说明)。支持数量、金额、资质等级与财务阈值。"""
    try:
        rule = json.loads(item.rule_json or "{}")
    except json.JSONDecodeError:
        rule = {}
    metric = rule.get("metric", "")
    if item.score_type != "objective":
        return 0.0, item.max_score, "非客观评分项"

    if metric == "performance_count":
        threshold = float(rule.get("threshold", 1))
        got = item.max_score if ctx["perf_count"] >= threshold else round(item.max_score * ctx["perf_count"] / threshold, 2)
        return got, round(item.max_score - got, 2), f"业绩数量 {ctx['perf_count']} / 阈值 {threshold:g}"
    if metric == "cert_count":
        threshold = float(rule.get("threshold", 1))
        got = item.max_score if ctx["cert_count"] >= threshold else round(item.max_score * ctx["cert_count"] / threshold, 2)
        return got, round(item.max_score - got, 2), f"证书数量 {ctx['cert_count']} / 阈值 {threshold:g}"
    if metric == "staff_cert_count":
        threshold = float(rule.get("threshold", 1))
        got = item.max_score if ctx["staff_cert_count"] >= threshold else round(item.max_score * ctx["staff_cert_count"] / threshold, 2)
        return got, round(item.max_score - got, 2), f"人员证书 {ctx['staff_cert_count']} / 阈值 {threshold:g}"
    if metric == "cert_level":
        required = str(rule.get("min_level") or "")
        required_rank = CERT_LEVEL_RANK.get(required)
        best_rank = min(
            (CERT_LEVEL_RANK[lv] for lv in ctx["cert_levels"] if lv in CERT_LEVEL_RANK),
            default=None,
        )
        ok = best_rank is not None and (required_rank is None or best_rank <= required_rank)
        got = item.max_score if ok else 0.0
        return got, round(item.max_score - got, 2), f"现有最高资质等级 {ctx['cert_levels'] or '未登记'} / 要求 {required or '未指定'}"
    if metric in ("performance_amount", "registered_capital", "revenue", "total_assets"):
        threshold = float(rule.get("threshold_wan", rule.get("threshold", 0)))
        actual = (
            sum(ctx["perf_amounts"])
            if metric == "performance_amount"
            else ctx[metric]
        )
        got = item.max_score if threshold and actual >= threshold else (
            round(item.max_score * actual / threshold, 2) if threshold else 0.0
        )
        label = {
            "performance_amount": "业绩合同总额",
            "registered_capital": "注册资本",
            "revenue": "上年营业收入",
            "total_assets": "总资产",
        }[metric]
        return got, round(item.max_score - got, 2), f"{label} {actual:g} 万 / 阈值 {threshold:g} 万"
    return 0.0, item.max_score, f"客观规则 metric={metric or '缺失'} 暂不支持，按0分计，请人工核算"


SCORE_EXTRACT_PROMPT = """你是评标办法结构化专家。从招标文件文本中抽取评分项，输出 JSON：
{{"model_name":"评标办法名称","items":[{{"item_name":"评分项名称","max_score":10,"score_type":"objective|subjective","rule_json":"{{}}","score_type_extra":"评分标准原文摘要"}}]}}

规则：
1. max_score 为该项满分，数字；
2. 能程序化计算的标 objective，rule_json 用以下之一：
   - 业绩数量：{{"metric":"performance_count","threshold":3}}
   - 证书数量：{{"metric":"cert_count","threshold":2}}
   - 人员证书数量：{{"metric":"staff_cert_count","threshold":3}}
   - 资质等级：{{"metric":"cert_level","min_level":"一级"}}
   - 业绩合同总额（万元）：{{"metric":"performance_amount","threshold_wan":1000}}
   - 注册资本（万元）：{{"metric":"registered_capital","threshold_wan":500}}
   - 上年营收（万元）：{{"metric":"revenue","threshold_wan":2000}}
   - 总资产（万元）：{{"metric":"total_assets","threshold_wan":1000}}
3. 其余标 subjective，score_type_extra 写评分标准原文（80字内）；
4. 只抽评分项，不抽资格要求；没有则返回 {{"model_name":"","items":[]}}。

招标文件文本：
{text}"""


@router.post("/projects/{project_id}/score-model/extract", response_model=ApiResponse)
def extract_score_model(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """从招标文件自动抽取评标办法/评分项（PRD F7：评标办法结构化抽取）。"""
    _get_project(db, project_id)
    if not settings.LLM_API_KEY:
        raise HTTPException(status_code=400, detail="未配置 LLM，无法自动抽取评分办法，请手工录入")
    file_ids = [f.id for f in db.query(TenderFile).filter(TenderFile.project_id == project_id).all()]
    chunks = db.query(TenderChunk).filter(TenderChunk.file_id.in_(file_ids)).all() if file_ids else []
    if not chunks:
        raise HTTPException(status_code=400, detail="请先上传并解析招标文件")
    keywords = re.compile(r"评分|得分|分值|评标|评审|业绩|证书|方案|售后|报价|加分|扣分")
    lines = [c.content for c in chunks if keywords.search(c.content or "")]
    text = "\n".join(lines)[:12000] or "\n".join(c.content for c in chunks)[:12000]
    raw = _llm_chat(SCORE_EXTRACT_PROMPT.format(text=text), timeout=180.0, scene="score")
    if not raw:
        raise HTTPException(status_code=502, detail="LLM 抽取失败，请重试或手工录入")
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        raise HTTPException(status_code=502, detail="LLM 返回格式异常，请重试或手工录入")
    try:
        payload = json.loads(raw[start : end + 1])
    except (ValueError, TypeError):
        raise HTTPException(status_code=502, detail="LLM 返回 JSON 解析失败，请重试或手工录入")

    items = [i for i in (payload.get("items") or []) if isinstance(i, dict) and float(i.get("max_score") or 0) > 0]
    if not items:
        raise HTTPException(status_code=400, detail="未从招标文件中识别到评分项，请手工录入")

    old = db.query(ScoreModel).filter(ScoreModel.project_id == project_id).first()
    if old is not None:
        db.delete(old)
        db.flush()
    model = ScoreModel(project_id=project_id, name=str(payload.get("model_name") or "评标办法自动抽取")[:128])
    db.add(model)
    db.flush()
    saved_items = []
    for item in items[:60]:
        score_type = "objective" if item.get("score_type") == "objective" else "subjective"
        rule_json = item.get("rule_json") or "{}"
        if not isinstance(rule_json, str):
            rule_json = json.dumps(rule_json, ensure_ascii=False)
        row = ScoreItem(
            score_model_id=model.id,
            item_name=str(item.get("item_name") or "评分项")[:128],
            max_score=float(item.get("max_score") or 0),
            score_type=score_type,
            rule_json=rule_json[:2000],
            score_type_extra=str(item.get("score_type_extra") or "")[:255],
        )
        db.add(row)
        saved_items.append(
            {
                "item_name": row.item_name,
                "max_score": row.max_score,
                "score_type": row.score_type,
                "rule_json": row.rule_json,
                "score_type_extra": row.score_type_extra,
            }
        )
    db.commit()
    write_audit(db, user, "create", "score_model", f"项目 {project_id} 自动抽取评分项 {len(saved_items)} 条")
    return ApiResponse(
        data={"model_id": model.id, "items": len(saved_items), "model_name": model.name, "score_items": saved_items}
    )


@router.post("/projects/{project_id}/score-model/apply-template", response_model=ApiResponse)
def apply_score_template(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """套用 F16 评分项模板库，快速建立可测算的评分模型（无需 LLM）。"""
    _get_project(db, project_id)
    templates = [t for t in (get_config_value(db, "score_templates") or []) if isinstance(t, dict)]
    items = [t for t in templates if float(t.get("max_score") or 0) > 0]
    if not items:
        raise HTTPException(status_code=400, detail="评分项模板库为空，请先在配置中心维护")

    old = db.query(ScoreModel).filter(ScoreModel.project_id == project_id).first()
    if old is not None:
        db.delete(old)
        db.flush()
    model = ScoreModel(project_id=project_id, name="评分项模板库")
    db.add(model)
    db.flush()
    saved_items = []
    for item in items[:60]:
        rule = item.get("rule") or {}
        row = ScoreItem(
            score_model_id=model.id,
            item_name=str(item.get("item_name") or "评分项")[:128],
            max_score=float(item.get("max_score") or 0),
            score_type="objective" if item.get("score_type") == "objective" else "subjective",
            rule_json=json.dumps(rule, ensure_ascii=False)[:2000],
            score_type_extra=str(item.get("criteria") or "")[:255],
        )
        db.add(row)
        saved_items.append(
            {
                "item_name": row.item_name,
                "max_score": row.max_score,
                "score_type": row.score_type,
                "rule_json": row.rule_json,
                "score_type_extra": row.score_type_extra,
            }
        )
    db.commit()
    write_audit(db, user, "create", "score_model", f"项目 {project_id} 套用评分模板 {len(saved_items)} 项")
    return ApiResponse(
        data={"model_id": model.id, "items": len(saved_items), "model_name": model.name, "score_items": saved_items}
    )


@router.post("/projects/{project_id}/score-calc", response_model=ApiResponse)
def score_calc(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """LLM + 规则双引擎测算：客观分程序精确计算，主观分 LLM 预估区间（RAG 匹配度回退）。"""
    _get_project(db, project_id)
    model = db.query(ScoreModel).filter(ScoreModel.project_id == project_id).first()
    if model is None:
        raise HTTPException(status_code=400, detail="请先保存评分模型（PUT score-model）")
    ctx = _score_context(db)

    detail, lost_points = [], []
    total_got, total_min, total_max = 0.0, 0.0, 0.0
    for item in model.items:
        if item.score_type == "subjective":
            lo_ratio, hi_ratio, note = _estimate_subjective(item, db)
            got_min = round(item.max_score * lo_ratio, 2)
            got_max = round(item.max_score * hi_ratio, 2)
            got_mid = round((got_min + got_max) / 2, 2)
            total_min += got_min
            total_got += got_mid
            total_max += item.max_score
            detail.append(
                {
                    "item_name": item.item_name,
                    "max_score": item.max_score,
                    "got": got_mid,
                    "lost": round(item.max_score - got_mid, 2),
                    "est_range": [got_min, got_max],
                    "note": note,
                }
            )
            if item.max_score - got_mid > 0:
                lost_points.append(
                    {
                        "item_name": item.item_name,
                        "lost": round(item.max_score - got_mid, 2),
                        "suggestion": f"“{item.item_name}”预估 {got_min:g}~{got_max:g} 分（满分 {item.max_score:g}）：{note}",
                    }
                )
            continue
        got, lost, note = _calc_score_item(item, ctx)
        total_got += got
        total_min += got
        total_max += item.max_score
        detail.append(
            {"item_name": item.item_name, "max_score": item.max_score, "got": got, "lost": lost, "note": note}
        )
        if lost > 0:
            lost_points.append(
                {
                    "item_name": item.item_name,
                    "lost": lost,
                    "suggestion": f"“{item.item_name}”预计失分 {lost:g} 分：{note}",
                }
            )
    total_got, total_min, total_max = round(total_got, 2), round(total_min, 2), round(total_max, 2)
    calc = ScoreCalc(
        score_model_id=model.id,
        total_min=total_min,
        total_max=total_max,
        detail_json=json.dumps(detail, ensure_ascii=False),
        lost_points_json=json.dumps(lost_points, ensure_ascii=False),
    )
    db.add(calc)
    db.commit()
    write_audit(db, user, "run", "score_calc", f"项目 {project_id} 评分测算：{total_min}~{total_max}（期望 {total_got}）")
    return ApiResponse(
        data={
            "calc_id": calc.id,
            "total": total_got,
            "total_min": total_min,
            "total_max": total_max,
            "detail": detail,
            "lost_points": lost_points,
        }
    )


# ---------- 6.1 多方案对比（PRD F7：不同报价/联合体策略下的得分模拟） ----------
class ScenarioAdjustIn(BaseModel):
    item_name: str = Field(min_length=1, max_length=128)
    delta: float = Field(ge=-100, le=100)


class ScenarioIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    adjustments: list[ScenarioAdjustIn] = Field(min_length=1)


@router.post("/projects/{project_id}/score-scenarios", response_model=ApiResponse)
def create_scenario(
    project_id: int,
    body: ScenarioIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """基于最新测算生成策略方案：对指定评分项按 delta 调整得分（clamp 到 [0, 满分]）。"""
    _get_project(db, project_id)
    model = db.query(ScoreModel).filter(ScoreModel.project_id == project_id).first()
    calc = (
        db.query(ScoreCalc)
        .join(ScoreModel, ScoreCalc.score_model_id == ScoreModel.id)
        .filter(ScoreModel.project_id == project_id)
        .order_by(ScoreCalc.id.desc())
        .first()
    )
    if model is None or calc is None:
        raise HTTPException(status_code=400, detail="请先保存评分模型并运行测算（score-calc）")

    base_detail = json.loads(calc.detail_json or "[]")
    adj_map = {a.item_name: a.delta for a in body.adjustments}
    detail, total = [], 0.0
    for item in base_detail:
        got = float(item.get("got", 0))
        max_score = float(item.get("max_score", 0))
        if item["item_name"] in adj_map:
            got = min(max(got + adj_map[item["item_name"]], 0.0), max_score)
        total += got
        detail.append({**item, "got": round(got, 2), "lost": round(max_score - got, 2)})
    scenario = ScoreScenario(
        project_id=project_id,
        name=body.name,
        base_calc_id=calc.id,
        adjustments_json=json.dumps([{"item_name": a.item_name, "delta": a.delta} for a in body.adjustments], ensure_ascii=False),
        detail_json=json.dumps(detail, ensure_ascii=False),
        total=round(total, 2),
        total_max=round(float(calc.total_max), 2),
    )
    db.add(scenario)
    db.commit()
    write_audit(db, user, "create", "score_scenario", f"项目 {project_id} 新建方案「{body.name}」：{scenario.total}/{scenario.total_max}")
    return ApiResponse(
        data={
            "id": scenario.id,
            "name": scenario.name,
            "base_total": calc.total_min,
            "total": scenario.total,
            "total_max": scenario.total_max,
            "delta": round(scenario.total - calc.total_min, 2),
            "detail": detail,
        }
    )


@router.get("/projects/{project_id}/score-scenarios", response_model=ApiResponse)
def list_scenarios(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _get_project(db, project_id)
    calc = (
        db.query(ScoreCalc)
        .join(ScoreModel, ScoreCalc.score_model_id == ScoreModel.id)
        .filter(ScoreModel.project_id == project_id)
        .order_by(ScoreCalc.id.desc())
        .first()
    )
    base_total = calc.total_min if calc else 0.0
    rows = db.query(ScoreScenario).filter(ScoreScenario.project_id == project_id).order_by(ScoreScenario.id.desc()).all()
    return ApiResponse(
        data={
            "base_total": base_total,
            "items": [
                {
                    "id": r.id,
                    "name": r.name,
                    "total": r.total,
                    "total_max": r.total_max,
                    "delta": round(r.total - base_total, 2),
                    "adjustments": json.loads(r.adjustments_json or "[]"),
                }
                for r in rows
            ],
        }
    )


@router.get("/projects/{project_id}/score-calc", response_model=ApiResponse)
def get_score_calc(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _get_project(db, project_id)
    calc = (
        db.query(ScoreCalc)
        .join(ScoreModel, ScoreCalc.score_model_id == ScoreModel.id)
        .filter(ScoreModel.project_id == project_id)
        .order_by(ScoreCalc.id.desc())
        .first()
    )
    if calc is None:
        return ApiResponse(data=None, message="尚未测算")
    return ApiResponse(
        data={
            "calc_id": calc.id,
            "total": calc.total_min,  # 兼容旧字段：取区间下界
            "total_min": calc.total_min,
            "total_max": calc.total_max,
            "detail": json.loads(calc.detail_json or "[]"),
            "lost_points": json.loads(calc.lost_points_json or "[]"),
            "created_at": calc.created_at,
        }
    )


# ---------- 7. 废标检查清单 ----------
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
    _get_project(db, pid)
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
    _get_project(db, pid)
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
    _get_project(db, pid)
    formal_reqs = (
        db.query(RequirementItem)
        .filter(RequirementItem.project_id == pid, RequirementItem.category == "formal")
        .all()
    )
    existing = {p.item_name for p in db.query(PrecheckItem).filter(PrecheckItem.project_id == pid).all()}
    created = 0
    for name in [f"响应：{r.content[:60]}" for r in formal_reqs] + list(FIXED_PRECHECK_ITEMS):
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
    _get_project(db, pid)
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
    _get_project(db, pid)
    items = db.query(PrecheckItem).filter(PrecheckItem.project_id == pid).all()
    reqs = (
        db.query(RequirementItem)
        .filter(RequirementItem.project_id == pid, RequirementItem.category == "formal")
        .all()
    )
    req_by_name = {f"响应：{r.content[:60]}": r for r in reqs}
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
    _get_project(db, pid)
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
    _get_project(db, pid)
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


@router.get("/projects/{pid}/precheck/gate", response_model=ApiResponse)
def precheck_gate(pid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """递交门禁：未勾选项与高危项清零才允许标记可递交。"""
    project = _get_project(db, pid)
    items = db.query(PrecheckItem).filter(PrecheckItem.project_id == pid).all()
    unchecked = sum(1 for i in items if not i.checked)
    high_risk = sum(1 for i in items if i.auto_result == "fail" and not i.checked)
    confirm_count = db.query(PrecheckConfirm).filter(PrecheckConfirm.project_id == pid).count()
    can_ready = len(items) > 0 and unchecked == 0 and high_risk == 0 and confirm_count > 0
    return ApiResponse(
        data={
            "stage": project.stage,
            "total": len(items),
            "checked": len(items) - unchecked,
            "unchecked": unchecked,
            "high_risk": high_risk,
            "confirm_count": confirm_count,
            "can_ready": can_ready,
        }
    )


@router.post("/projects/{pid}/precheck/finalize", response_model=ApiResponse)
def precheck_finalize(pid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """确认单通过且无漏项/高危项后，将项目置为“待递交”。"""
    project = _get_project(db, pid)
    items = db.query(PrecheckItem).filter(PrecheckItem.project_id == pid).all()
    if not items:
        raise HTTPException(status_code=400, detail="请先生成废标检查清单")
    unchecked = sum(1 for i in items if not i.checked)
    if unchecked:
        raise HTTPException(status_code=400, detail=f"还有 {unchecked} 项未核对完成，无法标记可递交")
    high_risk = sum(1 for i in items if i.auto_result == "fail" and not i.checked)
    if high_risk:
        raise HTTPException(status_code=400, detail=f"存在 {high_risk} 项高危预警，请处理后重试")
    if db.query(PrecheckConfirm).filter(PrecheckConfirm.project_id == pid).count() == 0:
        raise HTTPException(status_code=400, detail="请先生成递交前检查确认单")
    project.stage = "ready"
    db.commit()
    write_audit(db, user, "update", "tender_project", f"项目 {pid} 标记为可递交（检查项 {len(items)} 项）")
    return ApiResponse(data={"stage": project.stage, "total": len(items)})


@router.post("/projects/{pid}/submit", response_model=ApiResponse)
def mark_submitted(pid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """标记已递交：必须已通过递交门禁（stage=ready）。"""
    project = _get_project(db, pid)
    if project.stage != "ready":
        raise HTTPException(status_code=400, detail="项目尚未通过递交前检查，不能标记已递交")
    project.stage = "submitted"
    db.commit()
    write_audit(db, user, "update", "tender_project", f"项目 {pid} 标记为已递交")
    return ApiResponse(data={"stage": project.stage})


# ---------- 8. 标书草稿与组装 ----------
DRAFT_PROMPT = """你是投标文件编写专家。请针对下面的招标要求，写一段点对点应答草稿（150~250字）。

要求：
1. 先确认理解该要求，再说明我方满足情况；
2. 引用给定【我方证据】，不得编造未提供的材料；
3. 结尾给出明确承诺（如“完全响应”“按招标文件要求执行”）；
4. 若判定为 partial（部分符合），改为写一段澄清说明框架，说明已具备什么、缺什么、拟如何补充；
5. 只输出应答正文，不要标题、不要解释。

【招标要求】{content}
【判定】{verdict}（{reason}）
【我方证据】{evidence}
【可参考历史应答】{asset}"""


class DraftGenerateIn(BaseModel):
    new_version: bool = False


@router.post("/projects/{pid}/drafts/generate", response_model=ApiResponse)
def drafts_generate(
    pid: int,
    body: DraftGenerateIn | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _get_project(db, pid)
    results = (
        db.query(CheckResult)
        .filter(CheckResult.project_id == pid, CheckResult.verdict.in_(["pass", "partial"]))
        .all()
    )
    all_drafts = db.query(BidDraft).filter(BidDraft.project_id == pid).all()
    existing_req_ids = {d.requirement_id for d in all_drafts if d.requirement_id is not None}
    latest_version = max((d.version for d in all_drafts), default=0)
    new_version = bool(body and body.new_version)
    target_version = latest_version + 1 if new_version else (latest_version or 1)
    answer_templates = {
        str(t.get("category")): str(t.get("template") or "")
        for t in (get_config_value(db, "answer_templates") or [])
        if isinstance(t, dict) and t.get("category")
    }
    created = 0
    for r in results:
        if not new_version and r.requirement_id in existing_req_ids:
            continue
        req = db.get(RequirementItem, r.requirement_id)
        if req is None:
            continue
        verdict_text = "已完成满足" if r.verdict == "pass" else "基本满足"
        template = answer_templates.get(req.category) or "针对贵方第{item_no}项要求：{requirement}。我方{verdict_text}，并承诺按要求执行。"
        try:
            content = template.format(item_no=req.item_no, requirement=req.content, verdict_text=verdict_text)
        except (KeyError, IndexError, ValueError):
            content = f"针对贵方第{req.item_no}项要求：{req.content}。我方{verdict_text}，并承诺按要求执行。"
        source = "template"
        # 资产侧 RAG：检索相似历史应答，命中则复用（PRD F10）
        from app.rag import query as rag_query

        asset_text = ""
        asset_hits = rag_query("assets", req.content, n=1, min_similarity=0.4)
        if asset_hits and asset_hits[0]["metadata"].get("won"):
            asset_text = f"历史中标应答「{asset_hits[0]['metadata'].get('title', '')}」：{asset_hits[0]['document'][:200]}"
        if settings.LLM_API_KEY:
            llm_text = _llm_chat(
                DRAFT_PROMPT.format(
                    content=req.content[:500],
                    verdict=r.verdict,
                    reason=(r.reason or "")[:100],
                    evidence=(r.company_evidence or "未提供")[:300],
                    asset=asset_text or "无",
                ),
                timeout=90.0,
                scene="draft",
            )
            if llm_text and len(llm_text.strip()) >= 20:
                content = llm_text.strip()
                source = "llm"
        if source != "llm":
            if asset_text:
                source = "asset"
                content += f"\n参考{asset_text}"
            if r.verdict == "partial":
                content += f"需澄清说明：{r.reason}，我方将在答疑阶段进一步书面澄清。"
        db.add(BidDraft(project_id=pid, requirement_id=req.id, content=content, version=target_version, source=source))
        existing_req_ids.add(r.requirement_id)
        created += 1
    db.commit()
    write_audit(db, user, "create", "bid_draft", f"项目 {pid} 生成草稿 {created} 段（版本 v{target_version}）")
    return ApiResponse(data={"created": created, "version": target_version, "new_version": new_version})


def _draft_rows(db: Session, pid: int, version: int | None = None) -> list[BidDraft]:
    query = db.query(BidDraft).filter(BidDraft.project_id == pid)
    if version is not None:
        query = query.filter(BidDraft.version == version)
    return query.order_by(BidDraft.id).all()


def _requirement_map(db: Session, drafts: list[BidDraft]) -> dict[int, RequirementItem]:
    req_ids = {d.requirement_id for d in drafts if d.requirement_id}
    if not req_ids:
        return {}
    return {r.id: r for r in db.query(RequirementItem).filter(RequirementItem.id.in_(req_ids)).all()}


def _drafts_payload(db: Session, drafts: list[BidDraft]) -> list[dict]:
    reqs = _requirement_map(db, drafts)
    return [
        {
            "id": d.id,
            "requirement_id": d.requirement_id,
            "item_no": reqs[d.requirement_id].item_no if d.requirement_id in reqs else "",
            "requirement": reqs[d.requirement_id].content if d.requirement_id in reqs else "",
            "content": d.content,
            "version": d.version,
            "source": d.source,
            "created_at": d.created_at.isoformat() if d.created_at else None,
        }
        for d in drafts
    ]


@router.get("/projects/{pid}/drafts", response_model=ApiResponse)
def drafts_list(
    pid: int,
    version: int | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _get_project(db, pid)
    return ApiResponse(data=_drafts_payload(db, _draft_rows(db, pid, version)))


@router.get("/projects/{pid}/drafts/versions", response_model=ApiResponse)
def drafts_versions(pid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """草稿版本列表：每版条目数、来源分布与生成时间。"""
    _get_project(db, pid)
    groups: dict[int, dict] = {}
    for d in _draft_rows(db, pid):
        group = groups.setdefault(
            d.version,
            {"version": d.version, "count": 0, "sources": {}, "created_at": d.created_at},
        )
        group["count"] += 1
        group["sources"][d.source] = group["sources"].get(d.source, 0) + 1
        if d.created_at and (group["created_at"] is None or d.created_at < group["created_at"]):
            group["created_at"] = d.created_at
    data = [
        {
            **group,
            "created_at": group["created_at"].isoformat() if group["created_at"] else None,
        }
        for group in sorted(groups.values(), key=lambda g: -g["version"])
    ]
    return ApiResponse(data=data)


@router.get("/projects/{pid}/drafts/compare", response_model=ApiResponse)
def drafts_compare(
    pid: int,
    left: int,
    right: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """草稿版本对比：按要求维度标记新增/删除/修改/未变。"""
    _get_project(db, pid)
    left_rows = _draft_rows(db, pid, left)
    right_rows = _draft_rows(db, pid, right)
    if not left_rows or not right_rows:
        raise HTTPException(status_code=404, detail=f"草稿版本 v{left} 或 v{right} 不存在")

    def key(d: BidDraft):
        return d.requirement_id if d.requirement_id is not None else f"draft-{d.id}"

    left_map = {key(d): d for d in left_rows}
    right_map = {key(d): d for d in right_rows}
    reqs = _requirement_map(db, left_rows + right_rows)
    summary = {"added": 0, "removed": 0, "changed": 0, "same": 0}
    items = []
    for req_key in sorted(set(left_map) | set(right_map), key=str):
        old, new = left_map.get(req_key), right_map.get(req_key)
        if old and not new:
            status = "removed"
        elif new and not old:
            status = "added"
        elif (old.content or "").strip() != (new.content or "").strip():
            status = "changed"
        else:
            status = "same"
        summary[status] += 1
        req_id = old.requirement_id if old else new.requirement_id
        req = reqs.get(req_id) if req_id else None
        items.append(
            {
                "requirement_id": req_id,
                "item_no": req.item_no if req else "",
                "requirement": req.content if req else "",
                "status": status,
                "left_content": old.content if old else "",
                "right_content": new.content if new else "",
            }
        )
    return ApiResponse(data={"left": left, "right": right, "summary": summary, "items": items})


def _assemble_sections(project: TenderProject, drafts: list[BidDraft], db: Session) -> list[dict]:
    """按投标文件常用格式组装章节：投标函 / 资格证明 / 商务应答 / 技术应答 / 报价文件。

    每个章节带章节号，供预览目录与 Word 自动目录使用。
    """
    certs = db.query(CompanyCert).all()
    staff_certs = db.query(CompanyStaffCert).all()
    reqs = _requirement_map(db, drafts)
    business, tech = [], []
    for d in drafts:
        req = reqs.get(d.requirement_id) if d.requirement_id else None
        prefix = f"{req.item_no} " if req else ""
        paragraph = f"{prefix}{d.content}"
        if req and req.category in ("performance", "finance", "formal", "qualification"):
            business.append(paragraph)
        else:
            tech.append(paragraph)
    cert_lines = [f"{c.cert_name}（{c.cert_level or '等级见证书'}，有效期至 {c.valid_until or '见证书'}）" for c in certs]
    cert_lines += [f"人员证书：{s.staff_name} {s.cert_name}（{s.valid_until or '有效期见证书'}）" for s in staff_certs]
    return [
        {
            "no": 1,
            "title": "投标函",
            "paragraphs": [
                f"致招标人：我方已仔细研读《{project.name}》招标文件全部内容，自愿参加本项目投标，并完全接受招标文件的各项要求。"
            ],
        },
        {
            "no": 2,
            "title": "资格证明文件",
            "paragraphs": cert_lines or ["（详见附件资质证书、人员证书复印件）"],
        },
        {
            "no": 3,
            "title": "商务应答",
            "paragraphs": business or ["（商务条款逐条响应详见商务偏离表）"],
        },
        {
            "no": 4,
            "title": "技术应答",
            "paragraphs": tech or ["（技术应答详见技术标部分）"],
        },
        {
            "no": 5,
            "title": "报价文件",
            "paragraphs": ["（报价表、开标一览表及分项报价详见报价文件，大小写金额须一致）"],
        },
    ]


def _docx_response(project: TenderProject, sections: list[dict], suffix: str = ""):
    from docx import Document
    from docx.enum.text import WD_BREAK

    document = Document()
    document.add_heading(f"{project.name} 投标文件", level=0)
    document.add_paragraph(f"招标编号：{project.tender_no or '—'}    招标人：{project.tenderer or '—'}")

    # 自动目录：先写目录页，正文使用“第X章”标题，便于 Word 导航与打印
    document.add_heading("目录", level=1)
    for section in sections:
        document.add_paragraph(f"第{section.get('no', '')}章  {section['title']}")
    document.add_paragraph().add_run().add_break(WD_BREAK.PAGE)

    for section in sections:
        heading = f"第{section.get('no', '')}章 {section['title']}" if section.get("no") else section["title"]
        document.add_heading(heading, level=1)
        for paragraph in section.get("paragraphs") or []:
            document.add_paragraph(paragraph)
    buf = io.BytesIO()
    document.save(buf)
    filename = quote(f"{project.name}-投标文件{suffix}.docx")
    return StreamingResponse(
        io.BytesIO(buf.getvalue()),
        media_type=DOCX_MEDIA_TYPE,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


class BidDocSignIn(BaseModel):
    draft_version: int | None = None
    note: str = Field(default="", max_length=255)


@router.post("/projects/{pid}/bid-doc/sign", response_model=ApiResponse)
def sign_bid_doc(
    pid: int,
    body: BidDocSignIn | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """签发版本固化：将当前/指定草稿版本组装为不可变快照。"""
    project = _get_project(db, pid)
    draft_version = body.draft_version if body else None
    drafts = _draft_rows(db, pid, draft_version)
    if not drafts:
        raise HTTPException(status_code=400, detail="暂无可签发的草稿，请先生成应答草稿")
    used_draft_version = max(d.version for d in drafts)
    sections = _assemble_sections(project, drafts, db)
    latest = db.query(BidDocVersion).filter(BidDocVersion.project_id == pid).order_by(BidDocVersion.version.desc()).first()
    version = (latest.version + 1) if latest else 1
    row = BidDocVersion(
        project_id=pid,
        version=version,
        draft_version=used_draft_version,
        status="signed",
        note=(body.note if body else "") or "",
        sections_json=json.dumps(sections, ensure_ascii=False),
        created_by=user.username,
    )
    db.add(row)
    db.commit()
    write_audit(db, user, "create", "bid_doc_version", f"项目 {pid} 签发标书 v{version}（草稿 v{used_draft_version}）")
    return ApiResponse(
        data={
            "id": row.id,
            "version": version,
            "draft_version": used_draft_version,
            "note": row.note,
            "created_by": row.created_by,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "section_count": len(sections),
        }
    )


@router.get("/projects/{pid}/bid-doc/versions", response_model=ApiResponse)
def list_bid_doc_versions(pid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _get_project(db, pid)
    rows = db.query(BidDocVersion).filter(BidDocVersion.project_id == pid).order_by(BidDocVersion.version.desc()).all()
    return ApiResponse(
        data=[
            {
                "id": r.id,
                "version": r.version,
                "draft_version": r.draft_version,
                "status": r.status,
                "note": r.note,
                "created_by": r.created_by,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "section_count": len(json.loads(r.sections_json or "[]")),
            }
            for r in rows
        ]
    )


@router.get("/projects/{pid}/bid-doc/preview", response_model=ApiResponse)
def preview_bid_doc(
    pid: int,
    draft_version: int | None = None,
    signed_version: int | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """网页端分页预览：按签署快照或实时草稿组装章节。"""
    project = _get_project(db, pid)
    if signed_version is not None:
        row = (
            db.query(BidDocVersion)
            .filter(BidDocVersion.project_id == pid, BidDocVersion.version == signed_version)
            .first()
        )
        if row is None:
            raise HTTPException(status_code=404, detail=f"签发版本 v{signed_version} 不存在")
        sections = json.loads(row.sections_json or "[]")
        return ApiResponse(
            data={
                "mode": "signed",
                "version": row.version,
                "draft_version": row.draft_version,
                "note": row.note,
                "pages": len(sections),
                "toc": [
                    {"no": sec.get("no", idx), "title": sec.get("title", "")}
                    for idx, sec in enumerate(sections, 1)
                ],
                "sections": sections,
            }
        )
    drafts = _draft_rows(db, pid, draft_version)
    if not drafts:
        raise HTTPException(status_code=400, detail="暂无可预览的草稿，请先生成应答草稿")
    sections = _assemble_sections(project, drafts, db)
    return ApiResponse(
        data={
            "mode": "draft",
            "version": max(d.version for d in drafts),
            "pages": len(sections),
            "toc": [
                {"no": sec.get("no", idx), "title": sec.get("title", "")}
                for idx, sec in enumerate(sections, 1)
            ],
            "sections": sections,
        }
    )


@router.get("/projects/{pid}/bid-doc/export")
def export_bid_doc(
    pid: int,
    draft_version: int | None = None,
    signed_version: int | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    project = _get_project(db, pid)
    if signed_version is not None:
        row = (
            db.query(BidDocVersion)
            .filter(BidDocVersion.project_id == pid, BidDocVersion.version == signed_version)
            .first()
        )
        if row is None:
            raise HTTPException(status_code=404, detail=f"签发版本 v{signed_version} 不存在")
        return _docx_response(project, json.loads(row.sections_json or "[]"), f"-签发v{row.version}")
    drafts = _draft_rows(db, pid, draft_version)
    sections = _assemble_sections(project, drafts, db)
    suffix = f"-草稿v{max(d.version for d in drafts)}" if drafts else ""
    return _docx_response(project, sections, suffix)


# ---------- 9. 历史标书资产与中标率（F10） ----------
ASSET_META_FIELDS = ("industry", "amount_wan", "qualification", "strategy")
AMOUNT_BANDS = ["100万以下", "100-500万", "500-1000万", "1000万以上"]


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


def _asset_meta_map(db: Session) -> dict[int, AnswerAssetMeta]:
    return {m.asset_id: m for m in db.query(AnswerAssetMeta).all()}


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


def _amount_band(amount_wan: float) -> str:
    if not amount_wan or amount_wan <= 0:
        return ""
    if amount_wan < 100:
        return AMOUNT_BANDS[0]
    if amount_wan < 500:
        return AMOUNT_BANDS[1]
    if amount_wan < 1000:
        return AMOUNT_BANDS[2]
    return AMOUNT_BANDS[3]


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
    metas = _asset_meta_map(db)
    rows = db.query(AnswerAsset).order_by(AnswerAsset.id.desc()).all()
    return ApiResponse(data=[_asset_payload(a, metas.get(a.id)) for a in rows])


@router.get("/assets/winrate", response_model=ApiResponse)
def asset_winrate(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """中标率看板：按行业/金额区间/资质类型/应答策略关联中标结果。"""
    assets = db.query(AnswerAsset).all()
    metas = _asset_meta_map(db)
    won = sum(1 for a in assets if a.won)
    labeled = sum(1 for a in assets if a.id in metas)
    amounts = [m.amount_wan for m in metas.values() if m.amount_wan and m.amount_wan > 0]
    by_industry = _winrate_rows(assets, metas, lambda a, m: m.industry if m else "")
    by_qualification = _winrate_rows(assets, metas, lambda a, m: m.qualification if m else "")
    by_strategy = _winrate_rows(assets, metas, lambda a, m: m.strategy if m else "")
    by_amount_band = _winrate_rows(assets, metas, lambda a, m: _amount_band(m.amount_wan) if m else "")
    band_order = {band: idx for idx, band in enumerate(AMOUNT_BANDS)}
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
    asset = db.get(AnswerAsset, asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="应答资产不存在")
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
    asset = db.get(AnswerAsset, asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="应答资产不存在")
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
            db_rows = db.query(AnswerAsset).filter(AnswerAsset.id.in_(id_order)).all()
            rows = sorted(db_rows, key=lambda a: -id_order.get(a.id, 0))
    if not rows:
        query = db.query(AnswerAsset)
        if q:
            like = f"%{q}%"
            query = query.filter(or_(AnswerAsset.requirement_pattern.like(like), AnswerAsset.content.like(like)))
        rows = query.order_by(AnswerAsset.won.desc(), AnswerAsset.id.desc()).limit(50).all()
    metas = _asset_meta_map(db)
    data = []
    for asset in rows:
        payload = _asset_payload(asset, metas.get(asset.id))
        if asset.id in similarities:
            payload["similarity"] = similarities[asset.id]
        data.append(payload)
    return ApiResponse(data=data)


# ---------- 10. 法规库 ----------
class LawIn(BaseModel):
    law_name: str = Field(min_length=1, max_length=255)
    article_no: str = Field(default="", max_length=32)
    content: str = Field(min_length=1)


@router.post("/laws/import", response_model=ApiResponse)
def import_laws(items: list[LawIn], user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    docs = []
    for item in items:
        law = LawDoc(**item.model_dump())
        db.add(law)
        docs.append(law)
    db.commit()
    for law in docs:  # 法规侧向量入库（失败静默）
        _sync_law_row(law.id, law.law_name, law.article_no, law.content)
    write_audit(db, user, "create", "law_doc", f"导入法规 {len(items)} 条")
    return ApiResponse(data={"imported": len(items)})


@router.get("/laws", response_model=ApiResponse)
def list_laws(q: str = "", user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    query = db.query(LawDoc)
    if q:
        like = f"%{q}%"
        query = query.filter(or_(LawDoc.law_name.like(like), LawDoc.article_no.like(like), LawDoc.content.like(like)))
    rows = query.order_by(LawDoc.id).all()
    return ApiResponse(
        data=[
            {"id": l.id, "law_name": l.law_name, "article_no": l.article_no, "content": l.content}
            for l in rows
        ]
    )


# ---------- 10.1 合规问答（PRD F12：条款合法性咨询，法条引用回答） ----------
class LawQAIn(BaseModel):
    question: str = Field(min_length=1, max_length=500)


@router.post("/laws/qa", response_model=ApiResponse)
def law_qa(body: LawQAIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """法规侧 RAG 检索 + LLM 引用回答；无 LLM 时直接返回命中的法条原文。"""
    from app.rag import query as rag_query

    hits = rag_query("law", body.question, n=3, min_similarity=0.05)
    citations = [
        {
            "law_name": h["metadata"].get("law_name", ""),
            "article_no": h["metadata"].get("article_no", ""),
            "content": h["document"][:200],
        }
        for h in hits
    ]
    if not citations:  # 向量库不可用时回退 LIKE
        kw = (body.question or "")[:8]
        rows = db.query(LawDoc).filter(or_(LawDoc.content.like(f"%{kw}%"), LawDoc.law_name.like(f"%{kw}%"))).limit(3).all()
        citations = [{"law_name": r.law_name, "article_no": r.article_no, "content": r.content[:200]} for r in rows]

    if not citations:
        return ApiResponse(data={"answer": "法规库中未检索到与该问题相关的法条，请补充导入相关法规后重试。", "citations": []})

    if settings.LLM_API_KEY:
        law_block = "\n".join(f"- 《{c['law_name']}》{c['article_no']}：{c['content']}" for c in citations)
        prompt = (
            "你是招投标合规律师。仅依据【参考法条】回答用户问题，回答须引用法规名与条款号；"
            "参考法条不足以回答时明确说明。\n"
            f"【参考法条】\n{law_block}\n【问题】{body.question}\n"
            "只输出回答正文（200字内）。"
        )
        answer = _llm_chat(prompt, timeout=60.0, scene="qa")
        if answer:
            return ApiResponse(data={"answer": answer.strip(), "citations": citations})
    # 规则回退：拼接法条原文作为回答
    answer = "根据检索到的法条：\n" + "\n".join(f"《{c['law_name']}》{c['article_no']}：{c['content']}" for c in citations)
    return ApiResponse(data={"answer": answer, "citations": citations})


# ---------- 10.2 澄清函草稿生成（PRD F4/F14：对模糊/冲突要求的正式澄清问题函） ----------
class ClarifyIn(BaseModel):
    questions: list[str] = Field(min_length=1, max_length=20)
    extra_context: str = Field(default="", max_length=1000)


CLARIFY_PROMPT = """你是投标商务专员。将以下澄清问题整理为一封正式的《招标文件澄清问题函》。
格式要求：标题、称谓（致招标人）、引言、逐条列出问题（保留原意、表述严谨）、结尾（请求书面答复+落款占位）。
直接输出函件正文，不要解释。"""


def _clarify_template(project_name: str, questions: list[str], extra_context: str = "") -> str:
    """澄清函规则模板（Agent 与 API 共用兜底）。"""
    lines = [
        f"关于《{project_name}》招标文件的澄清问题函",
        "",
        "致招标人：",
        "",
        f"我方已仔细研读贵方《{project_name}》招标文件。为确保投标响应的准确性与完整性，"
        "现就招标文件中存在疑问的条款提请贵方书面澄清：",
        "",
    ]
    lines += [f"{i}. {q}" for i, q in enumerate(questions, 1)]
    if extra_context:
        lines += ["", f"补充说明：{extra_context}"]
    lines += [
        "",
        "请贵方在答疑截止时间前以书面形式予以答复。如上述问题涉及招标文件实质性内容变更，请依法以补充文件形式通知所有投标人。",
        "",
        "投标人（盖章）：____________",
        f"日期：{date.today().isoformat()}",
    ]
    return "\n".join(lines)


@router.post("/projects/{project_id}/clarification-draft", response_model=ApiResponse)
def clarification_draft(
    project_id: int,
    body: ClarifyIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    project = _get_project(db, project_id)
    questions = [q.strip() for q in body.questions if q.strip()]
    if not questions:
        raise HTTPException(status_code=400, detail="澄清问题不能为空")

    if settings.LLM_API_KEY:
        q_block = "\n".join(f"{i}. {q}" for i, q in enumerate(questions, 1))
        prompt = (
            f"{CLARIFY_PROMPT}\n项目名称：{project.name}\n"
            + (f"补充背景：{body.extra_context}\n" if body.extra_context else "")
            + f"澄清问题：\n{q_block}"
        )
        draft = _llm_chat(prompt, timeout=60.0, scene="clarify")
        if draft:
            return ApiResponse(data={"mode": "llm", "title": f"关于《{project.name}》招标文件的澄清问题函", "content": draft.strip()})

    return ApiResponse(
        data={
            "mode": "template",
            "title": f"关于《{project.name}》招标文件的澄清问题函",
            "content": _clarify_template(project.name, questions, body.extra_context),
        }
    )


# ---------- 11. 竞对分析 ----------
class AwardIn(BaseModel):
    project_name: str = Field(min_length=1, max_length=255)
    winner_name: str = Field(min_length=1, max_length=255)
    amount: str = Field(default="", max_length=64)
    award_date: date | None = None
    region: str = Field(default="", max_length=64)
    industry: str = Field(default="", max_length=64)


@router.post("/awards/import", response_model=ApiResponse)
def import_awards(items: list[AwardIn], user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    for item in items:
        db.add(AwardRecord(**item.model_dump()))
    db.commit()
    write_audit(db, user, "create", "award_record", f"导入中标记录 {len(items)} 条")
    return ApiResponse(data={"imported": len(items)})


@router.get("/competitors/summary", response_model=ApiResponse)
def competitors_summary(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.query(AwardRecord).all()
    grouped: dict[str, dict] = {}
    for r in rows:
        entry = grouped.setdefault(r.winner_name, {"winner": r.winner_name, "count": 0, "amounts": []})
        entry["count"] += 1
        if r.amount:
            entry["amounts"].append(r.amount)
    summary_list = sorted(grouped.values(), key=lambda x: x["count"], reverse=True)
    if summary_list:
        top = summary_list[0]
        summary_text = (
            f"共分析 {len(rows)} 条中标记录、{len(summary_list)} 家竞对；"
            f"最高频胜出者为「{top['winner']}」（{top['count']} 次），建议重点关注其报价与业绩策略。"
        )
    else:
        summary_text = "暂无中标记录，请先导入数据（POST /api/awards/import）。"
    return ApiResponse(data={"summary_text": summary_text, "competitors": summary_list})


# ---------- 11.1 中标率统计看板（PRD F13/F18：按行业/金额区间关联分析） ----------
def _amount_wan(text: str) -> float | None:
    """从金额文本解析万元数值："320万元"→320，"1.2亿"→12000，"850,000元"→85。"""
    t = (text or "").replace(",", "").replace("，", "")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(亿元|亿|万元|万|元)?", t)
    if not m:
        return None
    value = float(m.group(1))
    unit = m.group(2) or "元"
    if "亿" in unit:
        return value * 10000
    if "万" in unit:
        return value
    return value / 10000


AMOUNT_BANDS = [(0, 100, "100万以下"), (100, 500, "100-500万"), (500, 1000, "500-1000万"), (1000, float("inf"), "1000万以上")]


def _amount_band(amount_wan: float) -> str:
    """按万元金额返回所属区间标签（左闭右开，超界归入最后一档）。"""
    for lo, hi, label in AMOUNT_BANDS:
        if lo <= amount_wan < hi:
            return label
    return AMOUNT_BANDS[-1][2]


@router.get("/competitors/winrate", response_model=ApiResponse)
def competitors_winrate(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """中标结构分析：行业分布、金额区间分布、头部中标单位份额。"""
    rows = db.query(AwardRecord).all()
    by_industry: dict[str, dict] = {}
    bands = {label: {"band": label, "count": 0, "winners": set(), "amount_sum": 0.0} for _, _, label in AMOUNT_BANDS}
    unknown_amount = 0
    for r in rows:
        ind = (r.industry or "未分类").strip() or "未分类"
        entry = by_industry.setdefault(ind, {"industry": ind, "count": 0, "winners": set(), "amount_sum": 0.0})
        entry["count"] += 1
        entry["winners"].add(r.winner_name)
        wan = _amount_wan(r.amount or "")
        if wan is None:
            unknown_amount += 1
        else:
            entry["amount_sum"] += wan
            label = _amount_band(wan)
            bands[label]["count"] += 1
            bands[label]["winners"].add(r.winner_name)
            bands[label]["amount_sum"] += wan
    total = len(rows)
    industries = sorted(
        (
            {
                "industry": e["industry"],
                "count": e["count"],
                "share": round(e["count"] / total, 4) if total else 0.0,
                "winner_count": len(e["winners"]),
                "amount_sum_wan": round(e["amount_sum"], 2),
            }
            for e in by_industry.values()
        ),
        key=lambda x: -x["count"],
    )
    band_rows = [
        {
            "band": b["band"],
            "count": b["count"],
            "share": round(b["count"] / total, 4) if total else 0.0,
            "winner_count": len(b["winners"]),
            "amount_sum_wan": round(b["amount_sum"], 2),
        }
        for b in bands.values()
    ]
    top_winners = sorted(
        (
            {
                "winner": w,
                "count": c,
                "share": round(c / total, 4) if total else 0.0,
            }
            for w, c in Counter(r.winner_name for r in rows).items()
        ),
        key=lambda x: -x["count"],
    )[:10]
    return ApiResponse(
        data={
            "total_records": total,
            "unknown_amount": unknown_amount,
            "by_industry": industries,
            "by_amount_band": band_rows,
            "top_winners": top_winners,
        }
    )


def _winner_stats(rows: list[AwardRecord]) -> dict:
    amounts = [w for w in (_amount_wan(r.amount or "") for r in rows) if w is not None]
    industries = Counter(r.industry or "未分类" for r in rows)
    regions = Counter(r.region or "未分类" for r in rows)
    return {
        "count": len(rows),
        "amount_min_wan": round(min(amounts), 2) if amounts else None,
        "amount_max_wan": round(max(amounts), 2) if amounts else None,
        "amount_avg_wan": round(sum(amounts) / len(amounts), 2) if amounts else None,
        "industries": [{"name": k, "count": v} for k, v in industries.most_common(5)],
        "regions": [{"name": k, "count": v} for k, v in regions.most_common(5)],
    }


@router.get("/competitors/{winner}", response_model=ApiResponse)
def competitor_profile(winner: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """竞对画像：中标频次、报价区间、优势领域与 AI 竞争态势摘要。"""
    rows = (
        db.query(AwardRecord)
        .filter(AwardRecord.winner_name == winner)
        .order_by(AwardRecord.award_date.desc(), AwardRecord.id.desc())
        .all()
    )
    if not rows:
        raise HTTPException(status_code=404, detail="未找到该竞对的中标记录")
    stats = _winner_stats(rows)
    top_industry = stats["industries"][0]["name"] if stats["industries"] else "未分类"
    rule_summary = (
        f"竞对「{winner}」共中标 {stats['count']} 次，优势领域为{top_industry}"
        + (f"，报价区间 {stats['amount_min_wan']}~{stats['amount_max_wan']} 万元" if stats["amount_min_wan"] is not None else "")
        + (f"，平均报价 {stats['amount_avg_wan']} 万元" if stats["amount_avg_wan"] is not None else "")
        + "。"
    )
    summary = rule_summary
    if settings.LLM_API_KEY:
        prompt = (
            "你是招投标竞争情报分析师。根据竞对中标记录输出 120 字内的竞争态势摘要，"
            "包含优势行业、报价区间、可能的投标策略，不要编造数据。\n"
            f"竞对：{winner}\n中标次数：{stats['count']}\n行业分布：{stats['industries']}\n"
            f"报价区间：{stats['amount_min_wan']}~{stats['amount_max_wan']} 万元，平均 {stats['amount_avg_wan']} 万元\n"
            f"近期项目：{'; '.join(r.project_name for r in rows[:5])}"
        )
        llm_text = _llm_chat(prompt, timeout=60.0, scene="opportunity")
        if llm_text:
            summary = llm_text.strip()
    return ApiResponse(
        data={
            "winner": winner,
            "summary": summary,
            **stats,
            "awards": [
                {
                    "id": r.id,
                    "project_name": r.project_name,
                    "amount": r.amount,
                    "amount_wan": _amount_wan(r.amount or ""),
                    "award_date": r.award_date.isoformat() if r.award_date else None,
                    "region": r.region,
                    "industry": r.industry,
                }
                for r in rows
            ],
        }
    )


@router.get("/projects/{project_id}/competitor-brief", response_model=ApiResponse)
def project_competitor_brief(project_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """本次项目竞情简报：同项目历史记录 + 同行业对手与报价分布。"""
    project = _get_project(db, project_id)
    rows = db.query(AwardRecord).all()
    same_project = [
        r for r in rows if project.name and (project.name in r.project_name or r.project_name in project.name)
    ]
    peer = [r for r in rows if project.industry and (r.industry or "") == project.industry]
    grouped: dict[str, list[AwardRecord]] = {}
    for r in peer:
        grouped.setdefault(r.winner_name, []).append(r)
    peer_winners = []
    for winner, items in grouped.items():
        amounts = [w for w in (_amount_wan(i.amount or "") for i in items) if w is not None]
        peer_winners.append(
            {
                "winner": winner,
                "count": len(items),
                "avg_amount_wan": round(sum(amounts) / len(amounts), 2) if amounts else None,
            }
        )
    peer_winners.sort(key=lambda x: -x["count"])
    band_counter = Counter()
    for r in peer:
        wan = _amount_wan(r.amount or "")
        if wan is not None:
            band_counter[_amount_band(wan)] += 1
    peer_bands = [
        {"band": label, "count": band_counter.get(label, 0)}
        for _, _, label in AMOUNT_BANDS
    ]
    rule_summary = (
        f"本项目历史中标记录 {len(same_project)} 条；"
        f"同行业（{project.industry or '未分类'}）共 {len(peer)} 条中标记录，"
        f"主要对手 {len(peer_winners)} 家"
        + (f"，头部为「{peer_winners[0]['winner']}」（{peer_winners[0]['count']} 次）" if peer_winners else "")
        + "。"
    )
    summary = rule_summary
    if settings.LLM_API_KEY:
        prompt = (
            "你是招投标竞争情报分析师。根据以下数据写 120 字内的本项目竞情简报，"
            "包含主要对手、报价分布与投标策略建议，不要编造数据。\n"
            f"项目：{project.name}\n行业：{project.industry}\n预算：{project.budget}\n"
            f"同项目历史中标：{len(same_project)} 条\n同行业对手：{peer_winners[:5]}\n"
            f"同行业报价区间分布：{peer_bands}"
        )
        llm_text = _llm_chat(prompt, timeout=60.0, scene="opportunity")
        if llm_text:
            summary = llm_text.strip()
    return ApiResponse(
        data={
            "summary": summary,
            "project": {"id": project.id, "name": project.name, "industry": project.industry, "budget": project.budget},
            "same_project": [
                {
                    "winner": r.winner_name,
                    "project_name": r.project_name,
                    "amount": r.amount,
                    "award_date": r.award_date.isoformat() if r.award_date else None,
                }
                for r in same_project
            ],
            "peer_winners": peer_winners[:10],
            "peer_amount_bands": peer_bands,
        }
    )


# ---------- 12. Agent 投标助手（ReAct 循环 + 意图路由兜底 + MCP 工具调用） ----------
class AgentChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    mode: str = Field(default="auto", pattern="^(auto|router|react)$")
    attachment_id: str = Field(default="", max_length=64)


AGENT_UPLOAD_DIR = Path(settings.STORAGE_DIR) / "agent_uploads"
AGENT_ATTACHMENT_MAX_CHARS = 4000
_ATTACHMENT_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def _extract_agent_file_text(path: Path) -> str:
    """解析投标助手上传文件：PDF / Word / 纯文本。"""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        try:
            import pymupdf as fitz
        except ImportError:  # noqa: F401
            import fitz
        with fitz.open(path) as doc:
            return "\n".join(page.get_text() for page in doc)
    if suffix == ".docx":
        from docx import Document

        doc = Document(str(path))
        lines = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                cells = [c.text.strip() for c in row.cells if c.text.strip()]
                if cells:
                    lines.append(" | ".join(cells))
        return "\n".join(lines)
    data = path.read_bytes()
    for encoding in ("utf-8", "gbk"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="ignore")


def _load_agent_attachment(attachment_id: str) -> tuple[str, str]:
    """按 id 读取上传文件文本与文件名；非法 id / 文件不存在返回空。"""
    if not _ATTACHMENT_ID_RE.match(attachment_id or ""):
        return "", ""
    text_path = AGENT_UPLOAD_DIR / f"{attachment_id}.txt"
    if not text_path.exists():
        return "", ""
    name = ""
    meta_path = AGENT_UPLOAD_DIR / f"{attachment_id}.meta.json"
    if meta_path.exists():
        try:
            name = str(json.loads(meta_path.read_text(encoding="utf-8")).get("name") or "")
        except (ValueError, OSError):
            name = ""
    return name, text_path.read_text(encoding="utf-8", errors="ignore")[:AGENT_ATTACHMENT_MAX_CHARS]


@router.post("/agent/upload", response_model=ApiResponse)
def agent_upload(file: UploadFile, user: User = Depends(get_current_user)):
    """投标助手附件上传：解析文本后供后续对话引用。"""
    original = Path(file.filename or "file").name
    suffix = Path(original).suffix.lower()
    if suffix not in (".pdf", ".docx", ".txt", ".md"):
        raise HTTPException(status_code=400, detail="仅支持 .pdf / .docx / .txt / .md 文件")
    AGENT_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    saved = AGENT_UPLOAD_DIR / f"{token}{suffix}"
    saved.write_bytes(file.file.read())
    try:
        text = _extract_agent_file_text(saved)
    except Exception as exc:  # noqa: BLE001 解析失败清理临时文件
        saved.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"文件解析失败：{exc}")
    if not text.strip():
        saved.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="未从文件中提取到文本内容")
    (AGENT_UPLOAD_DIR / f"{token}.txt").write_text(text, encoding="utf-8")
    (AGENT_UPLOAD_DIR / f"{token}.meta.json").write_text(
        json.dumps({"name": original}, ensure_ascii=False), encoding="utf-8"
    )
    return ApiResponse(
        data={"id": token, "name": original, "chars": len(text), "preview": text[:200]}
    )


def _agent_router_reply(msg: str, user: User, db: Session) -> ApiResponse:
    """意图路由实现：LLM 不可用或 ReAct 失败时兜底，保证可预测、零模型依赖。"""
    from app.mcp import call_tool

    msg = msg.strip()
    traces: list[dict] = []
    uid = user.id

    def latest_project() -> TenderProject | None:
        return db.query(TenderProject).order_by(TenderProject.id.desc()).first()

    if re.search(r"合规|合法|违规|法规咨询", msg):
        # 法规侧 RAG + 引用回答（复用 law_qa 逻辑）
        resp = law_qa(LawQAIn(question=msg), user, db)
        reply = resp.data["answer"]
        traces.append(
            {"server": "rag", "tool": "law.search", "args": {"q": msg[:40]}, "ok": True,
             "summary": f"命中 {len(resp.data['citations'])} 条法条", "elapsed_ms": 0}
        )
        return ApiResponse(data={"reply": reply, "tools_used": traces})

    if re.search(r"澄清函|澄清问题|澄清", msg):
        # 汇总自查未通过项生成澄清函草稿
        traces.append(call_tool(db, uid, "mysql.latest_check_summary", {}))
        project = latest_project()
        if project is None:
            return ApiResponse(data={"reply": "暂无项目，请先创建项目并解析招标文件。", "tools_used": traces})
        bad_rows = (
            db.query(CheckResult)
            .filter(CheckResult.project_id == project.id, CheckResult.verdict.in_(["fail", "insufficient"]))
            .all()
        )
        questions = [
            f"请进一步明确该要求的判定口径与证明材料形式：「{(r.tender_quote or r.reason)[:60]}」" for r in bad_rows[:5]
        ]
        if not questions:
            reply = f"项目「{project.name}」暂无需澄清的未通过条款；如有具体疑问，可直接描述条款内容让我生成澄清函。"
        else:
            draft = _clarify_template(project.name, questions)
            reply = f"已生成澄清函草稿（{len(questions)} 条问题），开头如下：\n" + draft[:200] + "…\n完整草稿可调 POST /api/projects/{id}/clarification-draft 导出。"
        return ApiResponse(data={"reply": reply, "tools_used": traces})

    if re.search(r"信用|招标人|核验|资信", msg):
        # mock-credit-api：企业信用核验
        name_match = re.search(r"[\u4e00-\u9fa5A-Za-z0-9（）()]{2,20}?(?:公司|集团|企业|研究院|研究所)", msg)
        company = name_match.group(0) if name_match else (latest_project().name if latest_project() else "示例招标人有限公司")
        trace = call_tool(db, uid, "mock-credit-api.query_company_credit", {"company_name": company})
        traces.append(trace)
        if trace["ok"]:
            info = trace["result"]
            reply = (
                f"「{info['company_name']}」信用核验（模拟数据）：信用分 {info['credit_score']}（{info['credit_grade']} 级），"
                f"注册资本约 {info['registered_capital_wan']} 万元，"
                + ("存在经营异常记录，" if info["business_abnormal"] else "无经营异常，")
                + f"涉诉 {info['lawsuit_count']} 起。"
            )
            reply += "该公司存在投标限制风险，建议谨慎。" if info["bid_restriction"] else "未发现投标限制情形。"
        else:
            reply = f"信用核验失败：{trace['summary']}"
        return ApiResponse(data={"reply": reply, "tools_used": traces})

    if re.search(r"资格|能不能投|够格", msg):
        project = latest_project()
        traces.append(call_tool(db, uid, "mysql.query_projects", {"limit": 5}))
        traces.append(call_tool(db, uid, "mysql.latest_check_summary", {}))
        if project is None:
            return ApiResponse(data={"reply": "暂无项目，请先创建项目并解析招标文件。", "tools_used": traces})
        results = db.query(CheckResult).filter(CheckResult.project_id == project.id).all()
        if not results:
            reply = f"项目「{project.name}」尚未执行符合性自查，建议先上传招标文件并运行 check/run。"
        else:
            counter = Counter(r.verdict for r in results)
            bad = [r for r in results if r.verdict in ("fail", "insufficient")]
            reply = (
                f"项目「{project.name}」最新自查：共 {len(results)} 项要求，"
                f"符合 {counter.get('pass', 0)}、部分符合 {counter.get('partial', 0)}、"
                f"不符合 {counter.get('fail', 0)}、资料不足 {counter.get('insufficient', 0)}。"
            )
            if bad:
                reply += f"其中 {len(bad)} 项需处理，例如：{bad[0].tender_quote[:50]}。"
            else:
                reply += "整体资格条件满足，可以投标。"
        return ApiResponse(data={"reply": reply, "tools_used": traces})

    if re.search(r"风险|废标", msg):
        project = latest_project()
        traces.append(call_tool(db, uid, "mysql.latest_check_summary", {}))
        stars = (
            db.query(RequirementItem, CheckResult)
            .join(CheckResult, CheckResult.requirement_id == RequirementItem.id)
            .filter(
                RequirementItem.clause_nature.in_(["star", "star_inferred"]),
                CheckResult.verdict != "pass",
            )
            .all()
            if project
            else []
        )
        if stars:
            lines = "\n".join(f"- {req.item_no}（{r.verdict}）：{req.content[:60]}" for req, r in stars[:10])
            reply = f"发现 {len(stars)} 条实质性（★/推断）条款未确认符合，存在废标风险：\n{lines}"
        else:
            reply = "未发现未通过的实质性条款；建议仍按废标清单逐项人工核对（precheck）。"
        return ApiResponse(data={"reply": reply, "tools_used": traces})

    if re.search(r"找.*应答|历史|文件库|标书库", msg):
        quote_match = re.search(r"[“\"'](.+?)[”\"']", msg)
        if quote_match:
            candidates = [quote_match.group(1)]
        else:
            cleaned = re.sub(r"找|应答|历史|一下|有没有|相关|的|吗|？|\?|。|，", "", msg)
            candidates = re.findall(r"[\u4e00-\u9fa5]{2,6}", cleaned)
        keyword = (candidates[:1] or [""])[0]
        if keyword:
            traces.append(call_tool(db, uid, "filesystem.search_text_files", {"keyword": keyword, "max_hits": 5}))
        rows: list[AnswerAsset] = []
        for kw in (candidates[:6] if quote_match is None else candidates):
            like = f"%{kw}%"
            rows = (
                db.query(AnswerAsset)
                .filter(or_(AnswerAsset.requirement_pattern.like(like), AnswerAsset.content.like(like)))
                .all()
            )
            if rows:
                break
        if rows:
            reply = f"找到 {len(rows)} 条历史应答资产，例如：「{rows[0].title}」。可在标书编制时复用。"
        else:
            reply = "未找到匹配的历史应答资产，可先在 assets 中沉淀历史标书内容。"
        return ApiResponse(data={"reply": reply, "tools_used": traces})

    if re.search(r"得分|测算|多少分", msg):
        traces.append(call_tool(db, uid, "mysql.project_stats", {}))
        calc = db.query(ScoreCalc).order_by(ScoreCalc.id.desc()).first()
        if calc is None:
            reply = "尚未进行评分测算，请先保存评分模型并运行 score-calc。"
        else:
            lost = json.loads(calc.lost_points_json or "[]")
            reply = f"最新测算得分 {calc.total_min:g}/{calc.total_max:g} 分"
            if lost:
                reply += f"，主要失分点：{lost[0]['item_name']}（失分 {lost[0]['lost']:g}）。"
            else:
                reply += "，暂无预测失分点。"
        return ApiResponse(data={"reply": reply, "tools_used": traces})

    reply = (
        "我是投标助手，可以帮你：\n"
        "1) 资格评估：问“这个项目我们能不能投？”\n"
        "2) 废标风险：问“有哪些废标风险/★条款？”\n"
        "3) 信用核验：问“招标人 XX公司 信用如何？”\n"
        "4) 找历史应答：问“找一下关于售后服务的应答”。\n"
        "5) 得分测算：问“预计能得多少分？”\n"
        "6) 合规咨询：问“招标人要求垫资施工合规吗？”\n"
        "7) 澄清函：问“帮我生成澄清函”。"
    )
    return ApiResponse(data={"reply": reply, "tools_used": traces})


_AGENT_TOOLS_DOC = """
- mysql.query_projects {"limit": 5}：查询最近项目
- mysql.project_stats {}：项目/要求/判定统计
- mysql.latest_check_summary {"project_id": 0}：最新自查汇总（0 表示最新项目）
- filesystem.list_tender_files {}：招标文件列表
- filesystem.search_text_files {"keyword": "关键词", "max_hits": 5}：在文本库检索
- filesystem.read_text_file {"rel_path": "相对路径", "max_chars": 2000}：读取文本文件
- mock-credit-api.query_company_credit {"company_name": "企业名"}：企业信用核验
""".strip()


def _json_object(text: str) -> dict | None:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(text[start : end + 1])
        return value if isinstance(value, dict) else None
    except (ValueError, TypeError):
        return None


def _agent_react_reply(message: str, user: User, db: Session):
    """有界 ReAct：思考 → 调用只读工具 → 观察，最多 3 轮，再汇总回答。

    返回 (reply, traces, steps)；LLM 不可用或无法解析时返回 None，由调用方回退意图路由。
    """
    from app.mcp import call_tool

    traces: list[dict] = []
    steps: list[dict] = []
    observations: list[str] = []

    for index in range(3):
        history = "\n".join(observations) if observations else "（暂无）"
        prompt = (
            "你是投标助手，必须使用工具获取事实后回答。只输出 JSON，不要输出其它文字。\n"
            '输出格式：{"thought":"一句话推理","action":"工具名或 final","args":{},"answer":"action=final 时的回答"}\n'
            "规则：\n"
            "1) 需要项目/判定/文件/信用数据时先调用工具；\n"
            "2) 信息足够或无法再推进时 action=final，并在 answer 中给出结论；\n"
            "3) 不要臆测工具未返回的数据；\n"
            "4) 消息中若含【用户上传文件：...】，该段内容视为用户提供的可靠资料，可直接引用作答。\n"
            f"可用工具：\n{_AGENT_TOOLS_DOC}\n\n"
            f"用户问题：{message}\n"
            f"已执行：\n{history}"
        )
        raw = _llm_chat(prompt, timeout=60.0, scene="agent")
        obj = _json_object(raw or "")
        if obj is None:
            return None
        action = str(obj.get("action") or "").strip()
        thought = str(obj.get("thought") or "").strip()
        if action in ("final", "answer", "none", ""):
            answer = str(obj.get("answer") or thought).strip()
            if not answer:
                return None
            steps.append({"step": index + 1, "thought": thought, "action": "final", "ok": True})
            return answer, traces, steps
        args = obj.get("args") if isinstance(obj.get("args"), dict) else {}
        trace = call_tool(db, user.id, action, args)
        traces.append(trace)
        steps.append(
            {"step": index + 1, "thought": thought, "action": action, "ok": bool(trace.get("ok"))}
        )
        observations.append(f"{action} => {trace.get('summary', '')}")

    history = "\n".join(observations) or "（暂无）"
    answer = _llm_chat(
        "根据以下工具结果回答用户问题，只依据已返回的事实；信息不足时明确说明。\n"
        "若用户消息中包含【用户上传文件：...】，该段内容同样视为可靠资料，可直接引用。\n"
        f"用户问题：{message}\n工具结果：\n{history}",
        timeout=60.0,
        scene="agent",
    )
    if not answer:
        return None
    return answer.strip(), traces, steps


@router.post("/agent/chat", response_model=ApiResponse)
def agent_chat(body: AgentChatIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """auto：有 LLM 时走 ReAct，失败回退意图路由；router 强制规则路由。"""
    attach_name, attach_text = _load_agent_attachment(body.attachment_id)
    message = body.message
    if attach_text:
        message = f"{message}\n\n【用户上传文件：{attach_name or '未命名'}】\n{attach_text}"
    if body.mode == "router" or not settings.LLM_API_KEY:
        resp = _agent_router_reply(body.message, user, db)
        if attach_text:
            resp.data["attachment"] = {"name": attach_name, "chars": len(attach_text)}
        return resp
    result = _agent_react_reply(message, user, db)
    if result is None:
        resp = _agent_router_reply(body.message, user, db)
        resp.data["mode"] = "router"
        if attach_text:
            resp.data["attachment"] = {"name": attach_name, "chars": len(attach_text)}
        return resp
    reply, traces, steps = result
    return ApiResponse(
        data={
            "reply": reply,
            "tools_used": traces,
            "mode": "react",
            "steps": steps,
            "attachment": {"name": attach_name, "chars": len(attach_text)} if attach_text else None,
        }
    )


# ---------- 12.1 Agent 运行指标（PRD F18：工具调用成功率/任务完成率，真实调用数据） ----------
def _aggregate_agent_stats(logs: list, tasks: list) -> dict:
    """聚合 MCP 调用与任务数据（纯函数，便于单测）。logs 需有 success/tool_name/server_name/elapsed_ms。"""
    total = len(logs)
    ok_count = sum(1 for lg in logs if lg.success)
    by_tool: dict[str, dict] = {}
    for lg in logs:
        entry = by_tool.setdefault(
            lg.tool_name, {"tool": lg.tool_name, "server": lg.server_name, "calls": 0, "ok": 0, "elapsed_ms": 0}
        )
        entry["calls"] += 1
        entry["ok"] += 1 if lg.success else 0
        entry["elapsed_ms"] += lg.elapsed_ms
    tools = sorted(
        (
            {
                **{k: v for k, v in e.items() if k != "elapsed_ms"},
                "success_rate": round(e["ok"] / e["calls"], 4) if e["calls"] else 0.0,
                "avg_latency_ms": round(e["elapsed_ms"] / e["calls"], 1) if e["calls"] else 0.0,
            }
            for e in by_tool.values()
        ),
        key=lambda x: (-x["calls"], x["tool"]),
    )
    done = sum(1 for t in tasks if t.status == "done")
    return {
        "total_calls": total,
        "success_rate": round(ok_count / total, 4) if total else 0.0,
        "avg_latency_ms": round(sum(lg.elapsed_ms for lg in logs) / total, 1) if total else 0.0,
        "by_tool": tools,
        "tasks": {
            "total": len(tasks),
            "done": done,
            "completion_rate": round(done / len(tasks), 4) if tasks else 0.0,
        },
    }


@router.get("/agent/stats", response_model=ApiResponse)
def agent_stats(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """基于 mcp_tool_log 与 project_task 的运行指标（评测中台真实数据源）。"""
    from app.models.bidding import McpToolLog

    return ApiResponse(data=_aggregate_agent_stats(db.query(McpToolLog).all(), db.query(ProjectTask).all()))


# ---------- 13. 任务 ----------
def _requirement_task_label(content: str) -> str:
    """任务标题用的要求摘要：兼容历史导入的 {'page','text'} 文本，优先取要求句。"""
    _, text = _unwrap_imported_text(content or "")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in lines:
        if len(line) >= 8 and any(
            key in line for key in ("须", "应当", "不得", "不低于", "不少于", "至少", "提供", "要求")
        ):
            return line[:30]
    for line in lines:
        if len(line) >= 4:
            return line[:30]
    return (lines[0] if lines else text)[:30]


def _sync_project_tasks(db: Session, project_id: int) -> dict:
    """按项目进度自动生成/更新任务：要求确认、自查缺项补齐、复检通过自动完成。

    人工修改过（manual_override=True）的自动任务不再被自动覆盖。
    """
    results = db.query(CheckResult).filter(CheckResult.project_id == project_id).all()
    reqs = {
        r.id: r
        for r in db.query(RequirementItem).filter(RequirementItem.project_id == project_id).all()
    }
    tasks = db.query(ProjectTask).filter(ProjectTask.project_id == project_id).all()
    by_title = {t.title: t for t in tasks}
    created = updated = 0

    # 基线任务：要求抽取完成后提醒人工确认；自查完成后自动完成
    if reqs:
        title = f"确认抽取的要求（{len(reqs)} 条）"
        task = by_title.get(title)
        if task is None:
            task = ProjectTask(
                project_id=project_id,
                title=title,
                status="done" if results else "todo",
                source="auto",
            )
            db.add(task)
            by_title[title] = task
            created += 1
        elif task.source == "auto" and not task.manual_override:
            want = "done" if results else "todo"
            if task.status != want:
                task.status = want
                updated += 1

    # 自查缺项 → 补齐任务；复检通过 → 自动完成（人工改过的不覆盖）
    for result in results:
        req = reqs.get(result.requirement_id)
        if req is None:
            continue
        title = f"补齐：{_requirement_task_label(req.content)}"
        if len(title) <= len("补齐：") + 2:
            continue
        task = by_title.get(title)
        need_task = result.verdict in ("fail", "insufficient")
        if task is None:
            if need_task:
                task = ProjectTask(project_id=project_id, title=title, status="todo", source="auto")
                db.add(task)
                by_title[title] = task
                created += 1
            continue
        if task.source != "auto" or task.manual_override:
            continue
        if need_task and task.status == "done":
            task.status = "todo"
            updated += 1
        elif not need_task and task.status != "done":
            task.status = "done"
            updated += 1

    db.commit()
    return {"created": created, "updated": updated}


@router.post("/projects/{pid}/tasks/generate", response_model=ApiResponse)
def tasks_generate(pid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _get_project(db, pid)
    data = _sync_project_tasks(db, pid)
    write_audit(
        db, user, "create", "project_task",
        f"项目 {pid} 同步任务：新增 {data['created']}、更新 {data['updated']}",
    )
    if data["created"]:
        from app.api.notify import push_notice

        push_notice(db, user.id, f"已生成 {data['created']} 条待办任务", f"项目 {pid} 根据进度自动生成待办，请到任务看板分配处理。", "info")
    return ApiResponse(data=data)


class TaskIn(BaseModel):
    project_id: int
    title: str = Field(min_length=1, max_length=255)
    assignee: str = Field(default="", max_length=64)


class TaskPatch(BaseModel):
    status: str | None = Field(default=None, pattern="^(todo|doing|done)$")
    assignee: str | None = Field(default=None, max_length=64)


@router.get("/tasks", response_model=ApiResponse)
def list_tasks(
    project_id: int = 0,
    status: str = "",
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    q = db.query(ProjectTask)
    if project_id:
        q = q.filter(ProjectTask.project_id == project_id)
    if status:
        q = q.filter(ProjectTask.status == status)
    rows = q.order_by(ProjectTask.id.desc()).all()
    return ApiResponse(
        data=[
            {
                "id": t.id,
                "project_id": t.project_id,
                "title": t.title,
                "assignee": t.assignee,
                "status": t.status,
                "source": t.source,
                "manual_override": t.manual_override,
            }
            for t in rows
        ]
    )


@router.post("/tasks", response_model=ApiResponse)
def create_task(body: TaskIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _get_project(db, body.project_id)
    task = ProjectTask(project_id=body.project_id, title=body.title, assignee=body.assignee, status="todo", source="manual")
    db.add(task)
    db.commit()
    write_audit(db, user, "create", "project_task", f"新建任务：{body.title}")
    return ApiResponse(data={"id": task.id})


@router.patch("/tasks/{task_id}", response_model=ApiResponse)
def patch_task(task_id: int, body: TaskPatch, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    task = db.get(ProjectTask, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    if body.status is not None:
        task.status = body.status
    if body.assignee is not None:
        task.assignee = body.assignee
    task.manual_override = True
    db.commit()
    write_audit(db, user, "update", "project_task", f"更新任务 {task_id}")
    return ApiResponse(data={"id": task.id, "status": task.status, "assignee": task.assignee})


# ---------- 14. 判定口径与模板配置（F16） ----------
class ConfigIn(BaseModel):
    value: object = None


@router.get("/config", response_model=ApiResponse)
def list_platform_configs(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """返回 F16 全部配置项（含默认值、生效值与是否自定义）。"""
    return ApiResponse(data=list_configs(db))


@router.get("/config/{key}", response_model=ApiResponse)
def get_config(key: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    spec = DEFAULT_CONFIGS.get(key)
    return ApiResponse(
        data={
            "key": key,
            "title": spec["title"] if spec else key,
            "value": get_config_value(db, key),
            "default_value": spec["value"] if spec else None,
        }
    )


@router.put("/config/{key}", response_model=ApiResponse)
def put_config(
    key: str,
    body: ConfigIn,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    spec = DEFAULT_CONFIGS.get(key)
    if spec is not None and not isinstance(body.value, type(spec["value"])):
        raise HTTPException(status_code=400, detail=f"配置 {key} 类型应为 {type(spec['value']).__name__}")
    row = db.query(SystemConfig).filter(SystemConfig.key == key).first()
    value_json = json.dumps(body.value, ensure_ascii=False)
    if row is None:
        row = SystemConfig(key=key, value_json=value_json)
        db.add(row)
    else:
        row.value_json = value_json
    db.commit()
    write_audit(db, user, "update", "system_config", f"更新配置 {key}")
    return ApiResponse(data={"key": key, "value": get_config_value(db, key)})


@router.delete("/config/{key}", response_model=ApiResponse)
def reset_config(key: str, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    """恢复默认：删除自定义配置，回退内置默认值。"""
    db.query(SystemConfig).filter(SystemConfig.key == key).delete()
    db.commit()
    write_audit(db, user, "delete", "system_config", f"恢复默认配置 {key}")
    return ApiResponse(data={"key": key, "value": get_config_value(db, key), "is_custom": False})
