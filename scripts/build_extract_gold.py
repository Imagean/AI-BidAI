"""从真实人工标注构建抽取评测 gold（≥30 份真实招标文件）。

数据源：bid-app/bid.db 的 real_eval_item（label_status=human）
每个来源文件最多取 2 条，保证覆盖 ≥30 份文件。

输出：
  data/eval/extract_gold_real.jsonl
  data/eval/extract_gold_real_summary.json
"""
import json
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "bid-app" / "bid.db"
OUT = ROOT / "data" / "eval"


def main() -> int:
    if not DB.exists():
        print(f"数据库不存在：{DB}")
        return 1
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "select item_id, category, content, source_doc_id, source_title, source_url, "
        "page_start, page_end from real_eval_item "
        "where label_status='human' and expected != '' and content != '' "
        "order by source_doc_id, item_id"
    ).fetchall()
    conn.close()

    by_doc: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        if row["source_doc_id"]:
            by_doc[int(row["source_doc_id"])].append(row)

    sampled = []
    for doc_id in sorted(by_doc):
        for row in by_doc[doc_id][:2]:
            sampled.append(
                {
                    "id": row["item_id"],
                    "doc_id": doc_id,
                    "source_title": row["source_title"],
                    "source_url": row["source_url"],
                    "page_start": row["page_start"],
                    "page_end": row["page_end"],
                    "content": row["content"],
                    "category": row["category"],
                }
            )

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "extract_gold_real.jsonl").write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in sampled) + "\n", encoding="utf-8"
    )
    summary = {
        "labeled_total": len(rows),
        "docs": len(by_doc),
        "gold_items": len(sampled),
        "by_category": {},
    }
    for item in sampled:
        summary["by_category"][item["category"]] = summary["by_category"].get(item["category"], 0) + 1
    (OUT / "extract_gold_real_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        f"人工标注 {len(rows)} 条，覆盖 {len(by_doc)} 份真实文件；"
        f"gold 采样 {len(sampled)} 条 -> {OUT / 'extract_gold_real.jsonl'}"
    )
    if len(by_doc) < 30:
        print(f"警告：来源文件仅 {len(by_doc)} 份，未达到 30 份")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
