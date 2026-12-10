"""解压真实招标附件并抽取 PDF/DOCX 文本（按页保留，便于标注溯源）。

输入：data-platform/storage/real_tender/<source>/<announcement_id>/manifest.json（采集时生成）
输出：data/real/tender_texts/<announcement_id>.json
    {announcement_id,title,source_url,files:[...],pages:[{page,text}],chars}

用法：
    python scripts/extract_real_tender_texts.py
    python scripts/extract_real_tender_texts.py --limit 5
"""
import argparse
import json
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STORAGE = ROOT / "data-platform" / "storage" / "real_tender"
OUT_DIR = ROOT / "data" / "real" / "tender_texts"

# 非招标文件附件（委托协议/声明函/模板等）
SKIP_RE = re.compile(r"委托协议|委托代理|声明函|模板|承诺函|说明\.pdf|公告\.pdf|操作手册", re.IGNORECASE)


def _fix_zip_name(info: zipfile.ZipInfo) -> str:
    """ZIP 内中文名常见 GBK 编码，按需还原。"""
    name = info.filename
    if info.flag_bits & 0x800:
        return name
    try:
        return name.encode("cp437").decode("gbk")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return name


def _extract_zip(zip_path: Path, target_dir: Path) -> list[Path]:
    """安全解压 PDF/DOCX 到独立目录，返回解压后的文件列表。"""
    target_dir.mkdir(parents=True, exist_ok=True)
    extracted = []
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            name = _fix_zip_name(info)
            suffix = Path(name).suffix.lower()
            if info.is_dir() or suffix not in (".pdf", ".docx"):
                continue
            safe_name = re.sub(r'[\\/:*?"<>|]+', "_", Path(name).name)[:120]
            dest = target_dir / safe_name
            with zf.open(info) as src, open(dest, "wb") as dst:
                dst.write(src.read())
            extracted.append(dest)
    return extracted


def _pdf_pages(path: Path) -> list[dict]:
    try:
        import pymupdf as fitz
    except ImportError:  # noqa: F401
        import fitz
    pages = []
    with fitz.open(path) as doc:
        for i, page in enumerate(doc):
            text = page.get_text().strip()
            if len(text) >= 20:
                pages.append({"page": i + 1, "text": text})
    return pages


def _docx_text(path: Path) -> list[dict]:
    from docx import Document

    doc = Document(str(path))
    chunks = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                chunks.append(" | ".join(cells))
    text = "\n".join(chunks)
    return [{"page": 0, "text": text}] if len(text) >= 20 else []


def _pick_tender_files(files: list[Path]) -> list[Path]:
    """优先取文件名含“招标文件/采购文件”的 PDF，其次取最大的 PDF。"""
    pdfs = [f for f in files if f.suffix.lower() == ".pdf" and not SKIP_RE.search(f.name)]
    if not pdfs:
        return []
    preferred = [f for f in pdfs if re.search(r"招标文件|采购文件|磋商文件|谈判文件", f.name)]
    if preferred:
        return preferred[:1]
    return [max(pdfs, key=lambda p: p.stat().st_size)]


def process_dir(ann_dir: Path) -> dict | None:
    manifest_path = ann_dir / "manifest.json"
    if not manifest_path.exists():
        return None
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    attachments = manifest.get("attachments") or []
    files = [ann_dir / a["file"] for a in attachments if (ann_dir / a["file"]).exists()]
    if not files:
        return None

    extracted_dir = ann_dir / "extracted"
    candidates = list(files)
    for f in files:
        if f.suffix.lower() == ".zip":
            candidates.extend(_extract_zip(f, extracted_dir))
    tender_files = _pick_tender_files(candidates)
    if not tender_files:
        return None

    pages = _pdf_pages(tender_files[0])
    if not pages:
        for f in candidates:
            if f.suffix.lower() == ".docx" and re.search(r"招标文件|采购文件", f.name):
                pages = _docx_text(f)
                if pages:
                    tender_files = [f]
                    break
    if not pages:
        return None
    title = manifest.get("title", "")
    if not title:
        detail_path = ann_dir / manifest.get("detail_text", "detail.txt")
        if detail_path.exists():
            title = detail_path.read_text(encoding="utf-8", errors="ignore")[:120].strip()
    return {
        "announcement_id": int(ann_dir.name),
        "title": title,
        "source_url": manifest.get("source_url", ""),
        "files": [f.name for f in tender_files],
        "pages": pages,
        "chars": sum(len(p["text"]) for p in pages),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--storage", default=str(STORAGE))
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    ann_dirs = sorted(
        [p for p in Path(args.storage).glob("*/*") if p.is_dir() and p.name.isdigit()],
        key=lambda p: int(p.name),
    )
    if args.limit:
        ann_dirs = ann_dirs[: args.limit]
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    ok, skipped = [], 0
    for d in ann_dirs:
        result = process_dir(d)
        if result is None:
            skipped += 1
            continue
        (OUT_DIR / f"{result['announcement_id']}.json").write_text(
            json.dumps(result, ensure_ascii=False), encoding="utf-8"
        )
        ok.append(result)
        print(f"  [{result['announcement_id']}] {result['files'][0][:48]} 页数={len(result['pages'])} 字符={result['chars']}")

    print(f"\n完成：{len(ok)} 篇招标文件，跳过 {skipped} 个公告目录；输出 {OUT_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
