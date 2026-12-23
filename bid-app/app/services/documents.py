"""文档解析与要求抽取服务（API 路由与异步任务共用）。"""
import difflib
import json
import os
import re
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core import llm
from app.core.config import get_settings
from app.core.llm import parse_llm_array
from app.core.platform_config import get_config_value
from app.core.text import unwrap_imported_text
from app.models.bidding import CheckResult, LawDoc, RequirementItem, TenderChunk
from app.models.tender import TenderFile
from app.services.check import match_law_keyword
from app.services.rag_sync import sync_tender_chunks
from app.services.task_sync import sync_project_tasks

settings = get_settings()

# ---------- 1. 解析辅助 ----------
# 章节标题：第X章/第X部分，及两类前附表
CHAPTER_RE = re.compile(r"^第[一二三四五六七八九十百\d]+(?:章|部分)[、.．:：\s]*\S+")
SPECIAL_CHAPTERS = ("投标人须知前附表", "评标办法前附表")


def quality_path(file_path: str) -> Path:
    return Path(str(file_path) + ".quality.json")


def _write_quality(file_path: str, quality: dict) -> None:
    try:
        quality_path(file_path).write_text(json.dumps(quality, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def _ocr_pdf_page(page) -> str:
    """扫描页 OCR（EasyOCR 未安装/未启用/失败时返回空串，不阻断解析）。"""
    if not settings.TENDER_OCR_ENABLED:
        return ""
    try:
        import importlib.util

        if importlib.util.find_spec("easyocr") is None:
            return ""
        from app.ocr.cert_ocr import ocr_image

        fd, tmp_path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        try:
            page.get_pixmap(dpi=180).save(tmp_path)
            return ocr_image(tmp_path)
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    except Exception:  # noqa: BLE001 OCR 不可用时静默跳过
        return ""


def parse_tender_file_service(file_id: int, user, db: Session) -> dict:
    """解析招标/答疑文件为章节切片并写入解析质量报告。"""
    from app.core.audit import write_audit
    from app.integrations.n8n import push_event_async_safe

    tender_file = db.get(TenderFile, file_id)
    if tender_file is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    suffix = Path(tender_file.file_path).suffix.lower()
    tender_file.parse_status = "parsing"
    db.commit()
    db.query(TenderChunk).filter(TenderChunk.file_id == file_id).delete()
    chunk_count, chars = 0, 0
    current_chapter = ""
    collected_lines: list[str] = []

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
        collected_lines.append(line)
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
                page_no, text = unwrap_imported_text(raw)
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
            pages, text_pages, scanned_pages, ocr_pages = 0, 0, 0, 0
            for page in doc:
                pages += 1
                page_no = page.number + 1
                text = page.get_text()
                if len(text.strip()) >= 20:
                    text_pages += 1
                else:
                    scanned_pages += 1
                    ocr_text = _ocr_pdf_page(page)
                    if ocr_text.strip():
                        ocr_pages += 1
                        text = f"{text}\n{ocr_text}"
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
                "ocr_pages": ocr_pages,
                "chunks": chunk_count,
                "chars": chars,
                "note": (
                    f"扫描页 {ocr_pages} 页已 OCR 识别"
                    if ocr_pages
                    else ("scanned_pages>0 表示存在无文本层页面，建议 OCR" if scanned_pages else "全部页面含文本层")
                ),
            }
        tender_file.parse_status = "done"
        db.commit()
        if tender_file.file_type == "tender_doc":
            # 解析完成即从招标文件正文回填项目编号/预算/递交截止/招标人（仅填空字段）
            from app.models.tender import TenderProject
            from app.services.project_meta import apply_project_meta

            project = db.get(TenderProject, tender_file.project_id)
            if apply_project_meta(db, project, "\n".join(collected_lines)):
                db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        tender_file.parse_status = "failed"
        db.commit()
        raise HTTPException(status_code=400, detail="文件文本提取失败，请确认格式（PDF/DOCX）")

    _write_quality(tender_file.file_path, quality)
    write_audit(db, user, "update", "tender_file", f"解析文件 {file_id}，chunk={chunk_count}")
    push_event_async_safe(
        db,
        "parse.completed",
        {"file_id": file_id, "project_id": tender_file.project_id, "file_name": tender_file.file_name, "chunks": chunk_count},
    )
    return {"chunks": chunk_count, "quality": quality}


# ---------- 2. 要求抽取（规则 + 分段 LLM） ----------
REQ_FEATURE_RE = re.compile(
    r"须|应|具备|持有|提供|不得|超过|不低于|不少于|至少|★|▲|密封|盖章|份数"
    r"|及以上|以上|及以下|以下|以内|注册资本|营业收入|总资产|员工人数|万元|亿元"
)
CATEGORY_RULES = [
    (r"资质|等级", "qualification"),
    (r"业绩|合同", "performance"),
    (r"财务|资本|利润|营收|营业收入|总资产|员工|从业人员|人数", "finance"),
    (r"签|盖章|密封|份数", "formal"),
]
NUMERIC_RE = re.compile(
    r"(?:不低于|不少于|不超过|超过|至少)\s*(?:人民币)?\s*(\d+(?:\.\d+)?)"
    r"|(\d+(?:\.\d+)?)\s*(?:亿元|万元|元|个|项|家|份|年|人|名)(?:及以上|以上|及以下|以下)?"
)
DOCUMENT_RE = re.compile(r"提供|证书|证明|复印件|执照")
STAR_RE = re.compile(r"★|▲")
STAR_INFERRED_RE = re.compile(r"实质性|否决|无效标|拒绝")

EXTRACT_SYSTEM_PROMPT = """你是招投标文件分析专家。从给定的招标文件文本中抽取全部"要求条款"（对投标人提出的资格、业绩、财务、技术、形式、评分等要求）。
只输出一个JSON数组，不要任何解释或markdown代码块，每个元素格式：
{"content": "要求原文", "clause_nature": "star|star_inferred|normal", "category": "qualification|performance|finance|tech|formal|score", "judge_type": "boolean|numeric|document", "judge_value": "数值阈值或空字符串"}
规则：带★或明确写"实质性要求"的条款用star；写了"实质性"但无★用star_inferred；数值型阈值（如"不少于3个"）judge_type=numeric且judge_value填数字；形式要求（签字盖章/密封/份数）用formal。"""

# 分段 LLM 抽取参数：按字符预算分批，覆盖整份文件（不再固定截断批数）
EXTRACT_BATCH_CHARS = 6000
# 批次并行度：长招标文件可由串行改为多批并发，结果按批次顺序合并保证确定性
EXTRACT_BATCH_WORKERS = max(1, min(8, int(os.getenv("BIDAI_EXTRACT_WORKERS", "4"))))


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


def _enforce_star_nature(
    nature: str,
    content: str,
    direct_re: re.Pattern = STAR_RE,
    inferred_re: re.Pattern = STAR_INFERRED_RE,
) -> str:
    """★条款双通道：规则关键词命中强制标星，优先级高于 LLM 分类（PRD F4）。"""
    if direct_re.search(content or ""):
        return "star"
    if nature == "normal" and inferred_re.search(content or ""):
        return "star_inferred"
    return nature if nature in ("star", "star_inferred", "normal") else "normal"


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


def _normalize_llm_item(it: dict) -> dict | None:
    """对 LLM 单条输出做字段类型与枚举校验（JSON Schema 式强校验）。"""
    if not isinstance(it, dict):
        return None
    content = str(it.get("content", "")).strip()
    if not content:
        return None
    source_page = 0
    if content.startswith("[P") and "]" in content[:8]:
        try:
            source_page = int(content[2 : content.index("]")])
            content = content[content.index("]") + 1 :].strip()
        except ValueError:
            pass
    if not content:
        return None
    valid_cats = {"qualification", "performance", "finance", "tech", "formal", "score"}
    valid_natures = {"star", "star_inferred", "normal"}
    valid_judges = {"boolean", "numeric", "document"}
    judge_value = it.get("judge_value") or ""
    return {
        "content": content[:2000],
        "clause_nature": it.get("clause_nature") if it.get("clause_nature") in valid_natures else "normal",
        "category": it.get("category") if it.get("category") in valid_cats else "tech",
        "judge_type": it.get("judge_type") if it.get("judge_type") in valid_judges else "document",
        "judge_value": str(judge_value)[:64],
        "source_page": source_page,
    }


def _llm_extract_requirements(chunks) -> list[dict] | None:
    """分段 LLM 抽取要求条款：按字符预算分批调用，合并去重；全部失败返回 None 回退规则。"""
    if not settings.LLM_API_KEY or not chunks:
        return None
    lines = [f"[P{c.page_no}] {c.content.strip()}" for c in chunks if c.content.strip()]
    if not lines:
        return None
    batches: list[list[str]] = []
    current: list[str] = []
    size = 0
    for line in lines:
        if current and size + len(line) > EXTRACT_BATCH_CHARS:
            batches.append(current)
            current, size = [], 0
        current.append(line)
        size += len(line)
    if current:
        batches.append(current)

    def _extract_batch(batch: list[str]) -> list[dict] | None:
        prompt = f"{EXTRACT_SYSTEM_PROMPT}\n\n招标文件文本：\n" + "\n".join(batch)
        raw = llm.llm_chat(prompt, timeout=120.0, scene="extract")
        arr = parse_llm_array(raw)
        if arr is None:
            return None
        return [n for it in arr if (n := _normalize_llm_item(it)) is not None]

    # 并发提交各批次，map 按批次顺序回收结果，保证条款顺序与串行版一致
    workers = min(EXTRACT_BATCH_WORKERS, len(batches))
    if workers <= 1:
        batch_results = [_extract_batch(b) for b in batches]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            batch_results = list(pool.map(_extract_batch, batches))

    out: list[dict] = []
    succeeded = False
    for items in batch_results:
        if items is None:
            continue
        succeeded = True
        out.extend(items)
    return out if succeeded and out else ([] if succeeded else None)


def _clause_similarity(a: str, b: str) -> float:
    """两条要求原文的相似度（0~1），用于答疑条款覆盖旧条款的匹配。

    答疑条款常在原条款基础上扩写/修订，故子串包含关系直接视为同一条款（覆盖）；
    对非包含关系的短条款，字符相似度极易虚高（如"提供营业执照复印件"与
    "提供资质证书复印件"≈0.8）会造成不可逆误删，故仅在双方足够长时才用相似度。
    """
    left = re.sub(r"\s+", "", a or "")
    right = re.sub(r"\s+", "", b or "")
    if not left or not right:
        return 0.0
    shorter = left if len(left) <= len(right) else right
    if len(shorter) >= CLAUSE_SUBSTRING_MIN_LEN and (left in right or right in left):
        return 1.0  # 足够长的子串/扩写关系：视为同一条款的修订
    if len(left) < CLAUSE_MIN_MATCH_LEN or len(right) < CLAUSE_MIN_MATCH_LEN:
        return 0.0  # 短句且非长子串：拒绝相似度判定，防短泛化条款误删
    return difflib.SequenceMatcher(None, left, right).ratio()


# 答疑条款与原文条款的相似度阈值：达到即视为"答疑覆盖了原条款"
CLARIFICATION_OVERRIDE_RATIO = 0.6
# 相似度覆盖的最小条款长度（低于此值只按完全相同匹配，防短句误删）
CLAUSE_MIN_MATCH_LEN = 12
# 子串包含判定的最小长度（"须加盖公章"等短泛化条款不应因子串关系被自动覆盖）
CLAUSE_SUBSTRING_MIN_LEN = 8


def merge_clarification_requirements(
    db,
    project_id: int,
    file_id: int,
    new_rows: list[dict],
) -> int:
    """澄清答疑文件的版本合并（PRD F3）：覆盖被修订的旧条款，返回被覆盖条数。

    规则：
    1. 同一项目的更早版本答疑文件条款整体作废（以最新版本为准）；
    2. 本次答疑条款与招标/附件原条款高度相似时，原条款作废（由答疑条款取代）。
    """
    tender_file = db.get(TenderFile, file_id)
    if tender_file is None or tender_file.file_type != "clarification":
        return 0
    if not new_rows:
        # 本次未抽出任何条款时不得作废旧答疑条款，避免条款无替代直接丢失
        return 0

    files = db.query(TenderFile).filter(TenderFile.project_id == project_id).all()
    older_clarification_ids = {
        f.id
        for f in files
        if f.file_type == "clarification" and f.id != file_id and (f.version or 0) < (tender_file.version or 0)
    }
    existing = db.query(RequirementItem).filter(RequirementItem.project_id == project_id).all()
    # 答疑覆盖原条款按 PRD F3 执行（人工确认/裁决保护仅作用于同一答疑文件重抽，
    # 见 extract_requirements_service；招标原条款可被新答疑中的相似条款覆盖）。
    superseded: set[int] = set()
    for r in existing:
        if r.file_id in older_clarification_ids:
            superseded.add(r.id)
            continue
        # file_id 为空的孤儿条目/项目级条目不属于任何文件，禁止被答疑模糊匹配误删
        if r.file_id is None or r.file_id == file_id:
            continue
        for row in new_rows:
            if _clause_similarity(r.content, row.get("content", "")) >= CLARIFICATION_OVERRIDE_RATIO:
                superseded.add(r.id)
                break
    if not superseded:
        return 0
    db.query(CheckResult).filter(CheckResult.requirement_id.in_(superseded)).delete(
        synchronize_session=False
    )
    db.query(RequirementItem).filter(RequirementItem.id.in_(superseded)).delete(
        synchronize_session=False
    )
    return len(superseded)


def latest_file_version(db: Session, project_id: int, file_type: str) -> int:
    """项目指定类型文件的当前最高版本（0 表示尚未上传）。"""
    return (
        db.query(func.max(TenderFile.version))
        .filter(TenderFile.project_id == project_id, TenderFile.file_type == file_type)
        .scalar()
        or 0
    )


def _latest_clarification_extracted(db: Session, project_id: int, latest_version: int) -> bool:
    """项目最高版本答疑文件是否已抽出条款（未抽取时允许继续处理旧版本，便于先补抽）。"""
    latest_file = (
        db.query(TenderFile)
        .filter(
            TenderFile.project_id == project_id,
            TenderFile.file_type == "clarification",
            TenderFile.version == latest_version,
        )
        .first()
    )
    if latest_file is None:
        return False
    return bool(
        db.query(RequirementItem.id)
        .filter(RequirementItem.project_id == project_id, RequirementItem.file_id == latest_file.id)
        .first()
    )


def extract_requirements_service(file_id: int, user, db: Session) -> dict:
    """抽取文件要求项并写入要求库（含关联法规与任务同步）。"""
    from app.core.audit import write_audit

    tender_file = db.get(TenderFile, file_id)
    if tender_file is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    project_id = tender_file.project_id
    # 旧版答疑重抽时允许补抽本文件条款，但绝不触发“作废其他文件/更早版本条款”的覆盖逻辑：
    # 否则重抽 v1 会误删最新版本 v2 及招标原条款。最新版已抽取时仍直接拒绝（维持原契约）。
    skip_clarification_merge = False
    if tender_file.file_type == "clarification":
        latest_version = latest_file_version(db, project_id, "clarification")
        if (tender_file.version or 0) < latest_version:
            if _latest_clarification_extracted(db, project_id, latest_version):
                raise HTTPException(
                    status_code=400,
                    detail=f"该答疑文件为旧版本 v{tender_file.version}，请先解析并抽取最新版本 v{latest_version}",
                )
            skip_clarification_merge = True
    chunks = db.query(TenderChunk).filter(TenderChunk.file_id == file_id).order_by(TenderChunk.id).all()
    # 仅删除本文件旧要求及其对应的检查结果（保留其他文件已确认结果）；所有写操作延后到抽取成功后
    old_req_ids = [
        rid
        for (rid,) in db.query(RequirementItem.id)
        .filter(RequirementItem.project_id == project_id, RequirementItem.file_id == file_id)
        .all()
    ]
    # 答疑文件重抽时保护人工确认/人工裁决过的旧要求（同文件同样保留）；
    # 招标/附件文件按既有契约整文件替换（接受重新抽取结果）。
    protected_items: list[RequirementItem] = []
    if old_req_ids and tender_file.file_type == "clarification":
        confirmed_ids = {
            rid
            for (rid,) in db.query(RequirementItem.id)
            .filter(RequirementItem.id.in_(old_req_ids), RequirementItem.confirmed.is_(True))
            .all()
        }
        human_ids = {
            rid
            for (rid,) in db.query(CheckResult.requirement_id)
            .filter(CheckResult.requirement_id.in_(old_req_ids), CheckResult.human_confirmed.is_(True))
            .all()
        }
        protected_ids = confirmed_ids | human_ids
        protected_items = db.query(RequirementItem).filter(RequirementItem.id.in_(protected_ids)).all()
        old_req_ids = [rid for rid in old_req_ids if rid not in protected_ids]

    seen_quotes: set[str] = set()
    # 编号在项目内延续，避免多文件条目的 R 编号重复（保留的受保护条款也占用编号）
    seq = 0
    deletable_ids = set(old_req_ids)
    for rid, existing_no in db.query(RequirementItem.id, RequirementItem.item_no).filter(
        RequirementItem.project_id == project_id
    ).all():
        if rid in deletable_ids:
            continue
        digits = re.sub(r"\D", "", existing_no or "")
        if digits:
            seq = max(seq, int(digits))
    new_rows: list[dict] = []
    mode = "rules"
    direct_re, inferred_re = _star_patterns(get_config_value(db, "star_rules"))
    laws = [
        {"law_name": law.law_name, "article_no": law.article_no, "content": law.content}
        for law in db.query(LawDoc).all()
    ]

    # 1) LLM 优先抽取（分段调用；配置了密钥才启用）
    llm_items = _llm_extract_requirements(chunks)
    if llm_items:
        mode = "llm+rules"
        for it in llm_items:
            content = it["content"]
            if content in seen_quotes:
                continue
            seen_quotes.add(content)
            seq += 1
            nature = _enforce_star_nature(it["clause_nature"], content, direct_re, inferred_re)
            new_rows.append(
                {
                    "item_no": f"R{seq:03d}",
                    "clause_nature": nature,
                    "category": it["category"],
                    "content": content,
                    "source_page": it["source_page"],
                    "source_quote": content,
                    "judge_type": it["judge_type"],
                    "judge_value": it["judge_value"],
                    "law_citation": match_law_keyword(laws, it["category"], content),
                    "confidence": 0.9,
                }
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
        new_rows.append(
            {
                "item_no": f"R{seq:03d}",
                "clause_nature": nature,
                "category": category,
                "content": line,
                "source_page": chunk.page_no,
                "source_quote": line,
                "judge_type": judge_type,
                "judge_value": judge_value,
                "law_citation": match_law_keyword(laws, category, line),
                "confidence": confidence,
            }
        )

    # 受保护的人工确认条款不被新抽取出的相同/相似条款重复覆盖。
    # 注意：merge（答疑覆盖招标原条款）必须基于全量抽取结果 new_rows 判断哪些原条款被取代，
    # 否则被 kept_rows 过滤掉的相似行会导致招标原条款未作废、澄清条款又未插入，新旧条款共存冲突。
    merge_rows = list(new_rows)
    if protected_items and new_rows:
        protected_norms = {re.sub(r"\s+", "", item.content or "") for item in protected_items}
        kept_rows = []
        for row in new_rows:
            norm = re.sub(r"\s+", "", row["content"] or "")
            if norm in protected_norms or any(
                _clause_similarity(row["content"], item.content) >= CLARIFICATION_OVERRIDE_RATIO
                for item in protected_items
            ):
                continue
            kept_rows.append(row)
        new_rows = kept_rows

    # 抽取成功后再落库：事务内仅替换本文件（非受保护）要求与对应检查结果；
    # 答疑文件抽出为空时保留旧条款（docs/05 §4.3：空抽取不作废旧答疑）
    try:
        if old_req_ids and not (tender_file.file_type == "clarification" and not new_rows):
            db.query(CheckResult).filter(CheckResult.requirement_id.in_(old_req_ids)).delete(
                synchronize_session=False
            )
            db.query(RequirementItem).filter(RequirementItem.id.in_(old_req_ids)).delete(
                synchronize_session=False
            )
        merged = (
            0
            if skip_clarification_merge
            else merge_clarification_requirements(db, project_id, file_id, merge_rows)
        )
        count_added = 0
        for row in new_rows:
            db.add(RequirementItem(project_id=project_id, file_id=file_id, **row))
            count_added += 1
        db.commit()
    except Exception:
        db.rollback()
        raise
    sync_tender_chunks(db, project_id)  # 招标侧切片入向量库（失败静默）
    sync_project_tasks(db, project_id)  # 生成"确认抽取要求"待办
    from app.models.tender import TenderProject
    from app.services.project_meta import fill_project_meta_from_sources

    project = db.get(TenderProject, project_id)
    if fill_project_meta_from_sources(db, project):
        db.commit()
    write_audit(db, user, "create", "requirement_item", f"抽取要求 {count_added} 条（mode={mode}，文件 {file_id}）")
    return {"count": count_added, "mode": mode, "merged": merged}
