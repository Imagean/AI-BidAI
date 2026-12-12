"""导出真实评测标注任务为 CSV（Excel 可直接打开）。

用法：
    python scripts/export_annotation_csv.py
    python scripts/export_annotation_csv.py --pending-only
    python scripts/export_annotation_csv.py --out data/eval/my_annotation.csv
"""
import argparse
import csv
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bid-app"))
os.environ.setdefault("DATABASE_URL", f"sqlite:///{(ROOT / 'bid-app/bid.db').as_posix()}")

from app.db.session import SessionLocal  # noqa: E402
from app.models.bidding import RealEvalItem  # noqa: E402

FIELDS = [
    "item_id",
    "category",
    "nature",
    "content",
    "source_title",
    "page_start",
    "page_end",
    "expected",
    "materials",
    "label_status",
    "annotator",
]


def main() -> int:
    parser = argparse.ArgumentParser(description="导出真实评测标注任务 CSV")
    parser.add_argument("--out", type=Path, default=ROOT / "data/eval/annotation_template.csv")
    parser.add_argument("--pending-only", action="store_true", help="仅导出未人工确认的条目")
    parser.add_argument("--blind", action="store_true", help="盲标：清空 expected，AI 初稿放入 ai_expected 列")
    args = parser.parse_args()

    fields = list(FIELDS)
    if args.blind:
        fields.insert(fields.index("expected"), "ai_expected")

    with SessionLocal() as db:
        query = db.query(RealEvalItem)
        if args.pending_only:
            query = query.filter(RealEvalItem.label_status != "human")
        rows = query.order_by(RealEvalItem.item_id).all()

        args.out.parent.mkdir(parents=True, exist_ok=True)
        with open(args.out, "w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            for row in rows:
                payload = {
                    "item_id": row.item_id,
                    "category": row.category,
                    "nature": row.nature,
                    "content": row.content,
                    "source_title": row.source_title,
                    "page_start": row.page_start,
                    "page_end": row.page_end,
                    "expected": row.expected,
                    "materials": row.materials,
                    "label_status": row.label_status,
                    "annotator": row.annotator,
                }
                if args.blind:
                    payload["ai_expected"] = row.expected
                    payload["expected"] = ""
                    payload["label_status"] = "pending"
                    payload["annotator"] = ""
                writer.writerow(payload)

    print(f"已导出 {len(rows)} 条 -> {args.out}")
    if args.blind:
        print("盲标模式：请填写 expected 与 materials；ai_expected 仅作参考，不要直接照抄。")
    print("填写后用 import_annotation_csv.py 回填。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
