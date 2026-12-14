"""从真实招标文件（PDF 抽取文本）中抽取可核验要求，生成分层待标注清单。

输入：data/real/tender_texts/*.json（由 extract_real_tender_texts.py 生成）
输出：
  - data/real/tender_candidates.jsonl          全部候选要求
  - data/real/tender_annotation_queue.jsonl    分层抽样（默认 6 类 × 20 条）
  - data/real/tender_summary.json              统计摘要

用法：
    python scripts/build_tender_requirements.py
    python scripts/build_tender_requirements.py --limit 2 --per-category 10
"""
import argparse
import csv
import json
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
TEXT_DIR = ROOT / "data" / "real" / "tender_texts"
OUT_DIR = ROOT / "data" / "real"
DB_PATH = ROOT / "bid-app" / "bid.db"
GATEWAY = "http://127.0.0.1:8004"

CATEGORIES = ["qualification", "performance", "finance", "tech", "score", "formal"]

# 章节/要求强特征：用于给 chunk 打分，优先送资格、评标、技术、符合性章节
STRONG_CUES = (
    "资格要求", "资格审查", "评标办法", "评分标准", "评分细则", "符合性审查", "实质性要求",
    "技术参数", "技术规格", "采购需求", "业绩", "投标人须知前附表", "无效投标", "废标",
)
WEAK_CUES = ("须", "应当", "不得", "不低于", "不少于", "至少", "具备", "提供", "认证", "证书")

LLM_PROMPT = """你是招投标符合性审查专家。下面是真实招标文件的正文节选，请抽取“可核验”的投标要求。

只抽以下类型：
- qualification：具体资质/许可证/认证/证书（如医疗器械经营许可证、信息安全等级保护、CMMI）；
- performance：类似项目业绩的数量、金额、时间范围；
- finance：注册资本、审计报告、营收/资产门槛、纳税与社保要求；
- tech：技术参数、功能、配置、产地限制、节能环保要求；
- score：评分项、分值、加分/扣分条件；
- formal：签字盖章、密封、份数、装订、递交格式、投标有效期。

排除：
1. 法律法规通用条款（政府采购法第二十二条、独立承担民事责任、重大违法记录、信用中国、联合体、中小企业政策等）；
2. 平台操作（注册、登录、CA、账号、解密）；
3. 时间地点、联系人、预算、公告期限、纯合同条款。

每条 8~120 字，保留证书名、数值、年限、比例等关键限定；不得推断。没有可核验要求时返回空数组。

只输出 JSON：{{"requirements":[{{"content":"要求原文要点","category":"qualification","section":"资格审查"}}]}}

正文节选（第 {start}-{end} 页）：
{text}"""


def _norm(text: str) -> str:
    return re.sub(r"[\s，,、：:（）()]+", "", text)


def build_chunks(pages: list[dict], max_chars: int = 9000) -> list[dict]:
    chunks, cur, size = [], [], 0
    for pg in pages:
        text = pg["text"]
        if cur and size + len(text) > max_chars:
            chunks.append(cur)
            cur, size = [], 0
        cur.append(pg)
        size += len(text)
    if cur:
        chunks.append(cur)
    return [
        {
            "start": c[0]["page"],
            "end": c[-1]["page"],
            "text": "\n".join(p["text"] for p in c),
        }
        for c in chunks
    ]


def chunk_score(text: str) -> int:
    return sum(text.count(k) * 4 for k in STRONG_CUES) + sum(text.count(k) for k in WEAK_CUES)


def llm_extract(text: str, start: int, end: int, gateway: str) -> list[dict]:
    prompt = LLM_PROMPT.format(start=start, end=end, text=text)
    raw = ""
    for attempt in range(2):
        try:
            resp = httpx.post(
                f"{gateway}/llm/chat",
                json={"messages": [{"role": "user", "content": prompt}], "temperature": 0},
                headers={"X-API-Key": os.environ["GATEWAY_API_KEY"]} if os.environ.get("GATEWAY_API_KEY") else None,
                timeout=180,
            )
            resp.raise_for_status()
            raw = resp.json()["data"]["content"]
            break
        except Exception as exc:  # noqa: BLE001
            if attempt == 1:
                print(f"    [llm失败] p{start}-{end}: {exc}", flush=True)
                return []
    s, e = raw.find("{"), raw.rfind("}")
    if not (0 <= s < e):
        return []
    try:
        payload = json.loads(raw[s:e + 1])
    except (ValueError, TypeError):
        return []
    out = []
    for item in payload.get("requirements") or []:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content", "")).strip()
        category = str(item.get("category", "")).strip()
        if len(content) < 8 or len(content) > 160 or category not in CATEGORIES:
            continue
        out.append(
            {
                "category": category,
                "content": content,
                "section": str(item.get("section", "") or "")[:32],
            }
        )
    return out


SIG_TERMS = {
    "qualification": ("医疗器械经营许可证", "医疗器械生产许可证", "医疗器械注册证", "营业执照", "建造师",
                      "安全生产许可证", "信息安全", "等级保护", "涉密", "ISO", "CMMI", "ITSS", "认证证书", "资质证书"),
    "finance": ("审计报告", "财务报表", "纳税", "社保", "社会保障", "注册资本", "营收", "资产", "银行资信"),
    "formal": ("盖章", "密封", "份数", "装订", "签字", "格式", "有效期", "递交"),
    "score": ("评分", "分值", "加分", "扣分", "评分标准"),
    "performance": ("业绩", "类似项目", "同类项目", "合同"),
    "tech": ("参数", "配置", "功能", "性能", "接口", "兼容", "产地", "节能", "运维", "培训"),
}


def signature(sentence: str, category: str) -> str:
    # 业绩/评分类条款内容差异大，按内容去重；资格/财务按证书或材料类型归并
    if category in ("performance", "score"):
        return _norm(sentence)[:24]
    for term in SIG_TERMS.get(category, ()):
        if term in sentence:
            return term
    return _norm(sentence)[:24]


def load_titles(db_path: Path = DB_PATH) -> dict[int, str]:
    """从共享公告库取干净标题（采集详情正文开头含站点导航，不能直接当标题）。"""
    if not db_path.exists():
        return {}
    conn = sqlite3.connect(db_path)
    try:
        return {int(i): str(t) for i, t in conn.execute("select id,title from announcement")}
    finally:
        conn.close()


def stratified_sample(candidates: list[dict], per_category: int, id_start: int = 1) -> list[dict]:
    by_cat = defaultdict(list)
    for c in candidates:
        by_cat[c["category"]].append(c)
    selected = []
    for cat in CATEGORIES:
        buckets = defaultdict(list)
        for c in by_cat.get(cat, []):
            buckets[c["source_doc_id"]].append(c)
        doc_ids = sorted(buckets)
        picked = 0
        while picked < per_category and doc_ids:
            progressed = False
            for doc_id in doc_ids:
                if not buckets[doc_id]:
                    continue
                selected.append(buckets[doc_id].pop(0))
                picked += 1
                progressed = True
                if picked >= per_category:
                    break
            if not progressed:
                break
    for i, item in enumerate(selected, 1):
        item["id"] = f"tender-{id_start + i - 1:04d}"
        item["expected"] = ""  # 待人工标注
        item["materials"] = ""
        item["label_status"] = "pending"
    return selected


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--text-dir", default=str(TEXT_DIR))
    ap.add_argument("--per-category", type=int, default=20)
    ap.add_argument("--max-chunks-per-doc", type=int, default=6)
    ap.add_argument("--gateway", default=GATEWAY)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=4, help="LLM 并发数")
    ap.add_argument("--id-start", type=int, default=1, help="队列起始编号（避免与既有标注冲突）")
    ap.add_argument("--exclude-existing", action="store_true", help="排除 real_eval_item 中已有内容")
    ap.add_argument("--out-suffix", default="", help="输出文件后缀，如 _v2")
    args = ap.parse_args()

    files = sorted(Path(args.text_dir).glob("*.json"), key=lambda p: int(p.stem))
    if args.limit:
        files = files[: args.limit]
    titles = load_titles()
    existing_norm: set[str] = set()
    if args.exclude_existing and DB_PATH.exists():
        conn = sqlite3.connect(DB_PATH)
        try:
            existing_norm = {_norm(row[0]) for row in conn.execute("select content from real_eval_item") if row[0]}
        finally:
            conn.close()
        print(f"排除已有标注内容 {len(existing_norm)} 条", flush=True)
    print(f"招标文件 {len(files)} 篇", flush=True)

    docs_meta, tasks = [], []
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        doc_id = int(data["announcement_id"])
        chunks = build_chunks(data["pages"])
        ranked = sorted(chunks, key=lambda c: chunk_score(c["text"]), reverse=True)
        chosen = sorted(ranked[: args.max_chunks_per_doc], key=lambda c: c["start"])
        meta = {
            "doc_id": doc_id,
            "title": titles.get(doc_id) or data["title"][:120],
            "source_url": data["source_url"],
            "files": data.get("files") or [""],
            "chunks": chosen,
            "total_chunks": len(chunks),
        }
        index = len(docs_meta)
        docs_meta.append(meta)
        for order, ch in enumerate(chosen):
            tasks.append((index, order, ch))
        print(f"  doc {doc_id}：共 {len(chunks)} chunk，选 {len(chosen)}", flush=True)

    print(f"\n并发抽取 {len(tasks)} 个 chunk（workers={args.workers}）...", flush=True)
    extracted: dict[tuple[int, int], list[dict]] = {}
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {
            pool.submit(llm_extract, ch["text"], ch["start"], ch["end"], args.gateway): (index, order, ch)
            for index, order, ch in tasks
        }
        for done, future in enumerate(as_completed(futures), 1):
            index, order, ch = futures[future]
            try:
                items = future.result()
            except Exception as exc:  # noqa: BLE001
                items = []
                print(f"    [失败] doc {docs_meta[index]['doc_id']} p{ch['start']}-{ch['end']}: {exc}", flush=True)
            extracted[(index, order)] = items
            print(
                f"    [{done}/{len(tasks)}] doc {docs_meta[index]['doc_id']} "
                f"p{ch['start']}-{ch['end']} → {len(items)} 条",
                flush=True,
            )

    candidates, sig_counts = [], Counter()
    for index, meta in enumerate(docs_meta):
        seen_in_doc = set()
        for order, ch in enumerate(meta["chunks"]):
            for item in extracted.get((index, order), []):
                key = _norm(item["content"])
                if key in seen_in_doc:
                    continue
                if existing_norm and key in existing_norm:
                    continue
                seen_in_doc.add(key)
                sig = (item["category"], signature(item["content"], item["category"]))
                if sig_counts[sig] >= 10:  # 同类要求跨文件最多 10 条，保留多样性又防模板刷屏
                    continue
                sig_counts[sig] += 1
                candidates.append(
                    {
                        "id": f"cand-{len(candidates) + 1:05d}",
                        "category": item["category"],
                        "content": item["content"],
                        "section": item["section"],
                        "source_doc_id": meta["doc_id"],
                        "source_title": meta["title"],
                        "source_url": meta["source_url"],
                        "tender_file": meta["files"][0],
                        "page_start": ch["start"],
                        "page_end": ch["end"],
                        "nature": "star" if re.search(r"★|▲|实质性", item["content"]) else "normal",
                    }
                )

    queue = stratified_sample(candidates, args.per_category, args.id_start)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    suffix = args.out_suffix
    (OUT_DIR / f"tender_candidates{suffix}.jsonl").write_text(
        "\n".join(json.dumps(c, ensure_ascii=False) for c in candidates) + ("\n" if candidates else ""),
        encoding="utf-8",
    )
    (OUT_DIR / f"tender_annotation_queue{suffix}.jsonl").write_text(
        "\n".join(json.dumps(c, ensure_ascii=False) for c in queue) + ("\n" if queue else ""),
        encoding="utf-8",
    )
    csv_fields = [
        "id", "category", "content", "section", "source_title", "source_url",
        "tender_file", "page_start", "page_end", "expected", "materials", "label_status",
    ]
    with open(OUT_DIR / f"tender_annotation_queue{suffix}.csv", "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=csv_fields)
        writer.writeheader()
        writer.writerows({k: item.get(k, "") for k in csv_fields} for item in queue)

    summary = {
        "tender_docs": len(files),
        "candidates_total": len(candidates),
        "candidates_by_category": dict(Counter(c["category"] for c in candidates)),
        "queue_total": len(queue),
        "queue_by_category": dict(Counter(c["category"] for c in queue)),
        "queue_source_docs": len({c["source_doc_id"] for c in queue}),
        "label_status": "pending（expected/materials 待人工填写）",
    }
    (OUT_DIR / f"tender_summary{suffix}.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("\n" + json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
