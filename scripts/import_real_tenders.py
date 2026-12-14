"""把 data/real/tender_texts 中的真实招标文本重建为 DOCX，并导入 bid-app 项目库。

用途：补齐 W1 样本库（目标 30-50 份真实招标文件）。默认导入全部可读文档并解析。
幂等：同名项目已存在时跳过。
用法：
    python scripts/import_real_tenders.py                 # 导入全部并解析
    python scripts/import_real_tenders.py --limit 10
    python scripts/import_real_tenders.py --skip-parse     # 只入库不解析
"""
import argparse
import io
import json
import re
from pathlib import Path

import httpx
from docx import Document

ROOT = Path(__file__).resolve().parents[1]
API = "http://127.0.0.1:8001"
TEXT_DIR = ROOT / "data" / "real" / "tender_texts"


def build_docx(pages: list[str]) -> bytes:
    doc = Document()
    for page_text in pages:
        for line in str(page_text).splitlines():
            text = line.strip()
            if text:
                doc.add_paragraph(text[:2000])
        doc.add_page_break()
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def safe_name(title: str, fallback: str) -> str:
    name = re.sub(r"[\\/:*?\"<>|]", "_", title).strip()[:120]
    return name or fallback


def main() -> int:
    parser = argparse.ArgumentParser(description="导入真实招标文本样本")
    parser.add_argument("--limit", type=int, default=0, help="最多导入多少份（0=全部）")
    parser.add_argument("--skip-parse", action="store_true", help="只入库不解析")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划，不写入")
    args = parser.parse_args()

    docs = []
    for path in sorted(TEXT_DIR.glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        pages = [
            str(p.get("text") or "") if isinstance(p, dict) else str(p)
            for p in (payload.get("pages") or [])
        ]
        pages = [p for p in pages if p.strip()]
        if not pages:
            continue
        docs.append({"path": path, "title": str(payload.get("title") or path.stem), "pages": pages})
    if args.limit:
        docs = docs[: args.limit]

    print(f"待导入 {len(docs)} 份真实招标文件（总页数 {sum(len(d['pages']) for d in docs)}）")
    if args.dry_run:
        for doc in docs:
            print(f"  - {doc['title'][:60]}（{len(doc['pages'])} 页）")
        return 0

    with httpx.Client(base_url=API, timeout=180) as client:
        login = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
        login.raise_for_status()
        token = login.json()["data"]["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        existing = {
            item["name"]
            for item in client.get("/api/projects", headers=headers, params={"page_size": 200}).json()["data"]["items"]
        }

        imported = skipped = parsed = 0
        for index, doc in enumerate(docs, 1):
            name = safe_name(doc["title"], doc["path"].stem)[:255]
            if name in existing:
                skipped += 1
                print(f"[{index}/{len(docs)}] 跳过已存在：{name[:50]}")
                continue

            project = client.post(
                "/api/projects",
                headers=headers,
                json={"name": name, "region": "广东", "industry": "", "remark": "真实招标文本重建导入"},
            )
            project.raise_for_status()
            pid = project.json()["data"]["id"]

            docx_bytes = build_docx(doc["pages"])
            upload = client.post(
                f"/api/projects/{pid}/files",
                headers=headers,
                files={"file": (f"tender_{index:02d}.docx", docx_bytes, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
            )
            upload.raise_for_status()
            fid = upload.json()["data"]["id"]

            if not args.skip_parse:
                parsed_resp = client.post(f"/api/files/{fid}/parse", headers=headers)
                parsed_resp.raise_for_status()
                parsed += 1
                chunks = parsed_resp.json()["data"]["chunks"]
                print(f"[{index}/{len(docs)}] 导入并解析：{name[:40]}（{len(doc['pages'])} 页 / {chunks} 切片）")
            else:
                print(f"[{index}/{len(docs)}] 导入：{name[:40]}（{len(doc['pages'])} 页）")
            imported += 1

    print(f"完成：导入 {imported}，跳过 {skipped}，解析 {parsed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
