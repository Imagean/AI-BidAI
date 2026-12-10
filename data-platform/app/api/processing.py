"""数据加工接口（PRD F17）：文档解析、章节/表格抽取、数据集导出。"""
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import inspect, text

from app.core.config import get_settings
from app.crawler.service import _make_session

router = APIRouter()
settings = get_settings()

CHAPTER_RE = re.compile(r"^第[一二三四五六七八九十百\d]+(?:章|部分)[、.．:：\s]*\S+")
ALLOWED = {".pdf", ".docx"}


def _safe_name(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", Path(name).name)[:100]


def _parse_pdf(path: Path) -> tuple[list[dict], dict]:
    try:
        import pymupdf as fitz
    except ImportError:  # noqa: F401
        import fitz
    pages, text_pages, scanned_pages = 0, 0, 0
    chapters, current = {}, ""
    chunks = []
    with fitz.open(path) as doc:
        for page in doc:
            pages += 1
            text_value = page.get_text()
            if len(text_value.strip()) >= 20:
                text_pages += 1
            else:
                scanned_pages += 1
            for line in text_value.splitlines():
                line = line.strip()
                if not line:
                    continue
                if CHAPTER_RE.match(line):
                    current = line[:128]
                    chapters.setdefault(current, 0)
                chapters[current] = chapters.get(current, 0) + 1
                chunks.append({"page": page.number + 1, "chapter": current, "content": line[:2000]})
    quality = {
        "file_type": "pdf",
        "pages": pages,
        "text_pages": text_pages,
        "scanned_pages": scanned_pages,
        "chapters": len(chapters),
        "chunks": len(chunks),
        "chars": sum(len(c["content"]) for c in chunks),
    }
    return chunks, quality


def _parse_docx(path: Path) -> tuple[list[dict], dict]:
    from docx import Document

    doc = Document(str(path))
    chunks, current = [], ""
    paragraphs, tables = 0, 0
    for p in doc.paragraphs:
        line = p.text.strip()
        if not line:
            continue
        paragraphs += 1
        if CHAPTER_RE.match(line):
            current = line[:128]
        chunks.append({"page": 0, "chapter": current, "content": line[:2000]})
    for table in doc.tables:
        tables += 1
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                chunks.append({"page": 0, "chapter": current, "content": " | ".join(cells)[:2000]})
    quality = {
        "file_type": "docx",
        "paragraphs": paragraphs,
        "tables": tables,
        "chapters": len({c["chapter"] for c in chunks if c["chapter"]}),
        "chunks": len(chunks),
        "chars": sum(len(c["content"]) for c in chunks),
    }
    return chunks, quality


@router.post("/process/file")
async def process_file(file: UploadFile):
    """上传 PDF/DOCX，解析章节/表格/页面文本并落盘，返回质量报告与预览。"""
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in ALLOWED:
        raise HTTPException(status_code=400, detail="仅支持 .pdf / .docx")
    out_dir = Path(settings.STORAGE_DIR) / "processing"
    out_dir.mkdir(parents=True, exist_ok=True)
    saved = out_dir / f"{datetime.now().strftime('%Y%m%d%H%M%S')}_{_safe_name(file.filename or 'file')}"
    saved.write_bytes(await file.read())
    try:
        chunks, quality = _parse_pdf(saved) if suffix == ".pdf" else _parse_docx(saved)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"解析失败：{exc}")
    result_path = out_dir / f"{saved.stem}.text.json"
    result_path.write_text(
        json.dumps({"file": saved.name, "quality": quality, "chunks": chunks}, ensure_ascii=False),
        encoding="utf-8",
    )
    return {
        "code": 0,
        "message": "ok",
        "data": {
            "file": saved.name,
            "result_path": str(result_path),
            "quality": quality,
            "preview": chunks[:5],
        },
    }


class DatasetExportIn(BaseModel):
    kind: str = Field(default="announcement", pattern="^(announcement|requirement|annotation)$")


@router.post("/datasets/export")
def export_dataset(body: DatasetExportIn):
    """导出共享业务库数据为 JSONL 数据集（公告 / 要求项 / 标注集）。"""
    db = _make_session()
    try:
        if body.kind == "announcement":
            rows = db.execute(
                text(
                    "select title,source,region,industry,budget,publish_date,deadline,summary,source_url "
                    "from announcement order by id"
                )
            ).mappings().all()
        elif body.kind == "annotation":
            if not inspect(db.get_bind()).has_table("real_eval_item"):
                raise HTTPException(status_code=400, detail="标注表不存在，请先在 bid-app 生成真实评测队列")
            rows = db.execute(
                text(
                    "select id,item_id,category,content,section,source_doc_id,source_title,source_url,"
                    "tender_file,page_start,page_end,nature,expected,materials,label_status,annotator,updated_at "
                    "from real_eval_item order by id"
                )
            ).mappings().all()
        else:
            if not inspect(db.get_bind()).has_table("requirement_item"):
                raise HTTPException(status_code=400, detail="要求项表不存在，请先在 bid-app 抽取要求")
            rows = db.execute(
                text(
                    "select project_id,item_no,category,clause_nature,content,source_page,judge_type,judge_value "
                    "from requirement_item order by id"
                )
            ).mappings().all()
    finally:
        db.close()

    out_dir = Path(settings.STORAGE_DIR) / "datasets"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{body.kind}_{time.strftime('%Y%m%d_%H%M%S')}.jsonl"
    with open(out, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(dict(row), ensure_ascii=False, default=str) + "\n")
    return {
        "code": 0,
        "message": "ok",
        "data": {"kind": body.kind, "count": len(rows), "path": str(out), "size": out.stat().st_size},
    }


@router.get("/datasets")
def list_datasets():
    out_dir = Path(settings.STORAGE_DIR) / "datasets"
    if not out_dir.exists():
        return {"code": 0, "message": "ok", "data": []}
    rows = [
        {
            "name": p.name,
            "size": p.stat().st_size,
            "created_at": datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc).isoformat(),
        }
        for p in sorted(out_dir.glob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True)
    ]
    return {"code": 0, "message": "ok", "data": rows}
