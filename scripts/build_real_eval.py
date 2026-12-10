"""把已标注的真实评测条目导出为评测集 JSONL（供 eval_model_compare_v4.py 使用）。

校验口径（PRD F18）：
  - 总标注 ≥100 条；
  - 6 个类别各 ≥10 条；
  - expected 必填且合法；
  - 判 pass/partial/fail 必须有 materials（企业资料面）。

用法：
    python scripts/build_real_eval.py
    python scripts/build_real_eval.py --allow-partial   # 调试：未达标也导出
"""
import argparse
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "bid-app" / "bid.db"
OUT_DIR = ROOT / "data" / "eval"
CATEGORIES = ("qualification", "performance", "finance", "tech", "score", "formal")
VERDICTS = ("pass", "partial", "fail", "insufficient")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(DB_PATH))
    ap.add_argument("--out", default=str(OUT_DIR / "real_judge_eval.jsonl"))
    ap.add_argument("--min-total", type=int, default=100)
    ap.add_argument("--min-per-category", type=int, default=10)
    ap.add_argument("--allow-partial", action="store_true")
    ap.add_argument("--include-ai-draft", action="store_true", help="把 ai_draft 也纳入（仅用于初评，不可对外）")
    args = ap.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"数据库不存在：{db_path}，请先运行 scripts/import_real_eval_queue.py")
        return 1

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    statuses = ("human", "ai_draft") if args.include_ai_draft else ("human",)
    placeholders = ",".join("?" for _ in statuses)
    try:
        rows = conn.execute(
            f"select * from real_eval_item where expected != '' and label_status in ({placeholders}) order by item_id",
            statuses,
        ).fetchall()
        ai_draft = conn.execute(
            "select count(*) from real_eval_item where expected != '' and label_status = 'ai_draft'"
        ).fetchone()[0]
    finally:
        conn.close()

    errors, items = [], []
    by_cat = Counter()
    for row in rows:
        expected = (row["expected"] or "").strip()
        materials = (row["materials"] or "").strip()
        if expected not in VERDICTS:
            errors.append(f"{row['item_id']}：expected 非法（{expected}）")
            continue
        if expected in ("pass", "partial", "fail") and not materials:
            errors.append(f"{row['item_id']}：{expected} 缺 materials")
            continue
        by_cat[row["category"]] += 1
        items.append(
            {
                "id": row["item_id"],
                "category": row["category"],
                "content": row["content"],
                "materials": materials,
                "expected": expected,
                "key": row["item_id"],
                "source": {
                    "title": row["source_title"],
                    "url": row["source_url"],
                    "file": row["tender_file"],
                    "page_start": row["page_start"],
                    "page_end": row["page_end"],
                },
            }
        )

    missing = []
    if ai_draft and not args.include_ai_draft:
        missing.append(f"{ai_draft} 条 AI 草稿待人工确认")
    if len(items) < args.min_total:
        missing.append(f"总标注 {len(items)}/{args.min_total}")
    for cat in CATEGORIES:
        if by_cat.get(cat, 0) < args.min_per_category:
            missing.append(f"{cat} {by_cat.get(cat, 0)}/{args.min_per_category}")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    summary = {
        "labeled": len(items),
        "ai_draft": int(ai_draft),
        "label_mode": "ai_draft（初评，不可对外）" if args.include_ai_draft else "human",
        "by_category": {cat: by_cat.get(cat, 0) for cat in CATEGORIES},
        "by_verdict": dict(Counter(i["expected"] for i in items)),
        "errors": errors[:50],
        "missing": missing,
        "ready": not missing and not errors,
    }
    (OUT_DIR / "real_judge_eval_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if (missing or errors) and not args.allow_partial:
        print("\n未达标：补齐标注后重跑。可用 --allow-partial 仅做流程冒烟。")
        return 2

    out_path = Path(args.out)
    if args.include_ai_draft and out_path.name == "real_judge_eval.jsonl":
        out_path = out_path.with_name("real_judge_eval_ai_draft.jsonl")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        "\n".join(json.dumps(i, ensure_ascii=False) for i in items) + ("\n" if items else ""),
        encoding="utf-8",
    )
    print(f"\n评测集已导出：{out_path}（{len(items)} 条）")
    print(
        "下一步：\n"
        f"  python scripts/eval_model_compare_v4.py --eval-file {out_path} "
        f"--adapter=qwen25-7b-bidstyle-lora-v3"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
