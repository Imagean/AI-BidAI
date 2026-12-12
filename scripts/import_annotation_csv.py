"""回填人工标注 CSV 到 real_eval_item 表。

规则：
- expected 只能为空或 pass/partial/fail/insufficient
- expected 为 pass/partial/fail 时必须填写 materials（企业资料面）
- 回填成功后 label_status=human，annotator 默认为 --annotator

用法：
    python scripts/import_annotation_csv.py --csv data/eval/annotation_template.csv
    python scripts/import_annotation_csv.py --csv ... --dry-run
    python scripts/import_annotation_csv.py --csv ... --annotator 张三
"""
import argparse
import csv
import os
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bid-app"))
os.environ.setdefault("DATABASE_URL", f"sqlite:///{(ROOT / 'bid-app/bid.db').as_posix()}")

from app.db.session import SessionLocal  # noqa: E402
from app.models.bidding import RealEvalItem  # noqa: E402

VERDICTS = {"", "pass", "partial", "fail", "insufficient"}
NEED_MATERIALS = {"pass", "partial", "fail"}


def _read_rows(path: Path) -> list[dict]:
    for encoding in ("utf-8-sig", "gbk"):
        try:
            with open(path, encoding=encoding, newline="") as handle:
                return list(csv.DictReader(handle))
        except UnicodeDecodeError:
            continue
    raise SystemExit("无法识别 CSV 编码，请在 Excel 中另存为「CSV UTF-8（逗号分隔）」后重试")


def main() -> int:
    parser = argparse.ArgumentParser(description="回填真实评测人工标注 CSV")
    parser.add_argument("--csv", type=Path, required=True)
    parser.add_argument("--annotator", default="human")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if not args.csv.exists():
        raise SystemExit(f"CSV 不存在：{args.csv}")

    stats = Counter()
    errors: list[str] = []
    rows = _read_rows(args.csv)

    with SessionLocal() as db:
        for line_no, row in enumerate(rows, start=2):
            item_id = (row.get("item_id") or "").strip()
            expected = (row.get("expected") or "").strip().lower()
            materials = (row.get("materials") or "").strip()
            if not item_id:
                errors.append(f"第 {line_no} 行缺少 item_id")
                continue
            if expected not in VERDICTS:
                errors.append(f"{item_id}: expected 非法（{expected}）")
                continue
            if expected in NEED_MATERIALS and not materials:
                errors.append(f"{item_id}: 判 {expected} 必须填写 materials")
                continue

            item = db.query(RealEvalItem).filter(RealEvalItem.item_id == item_id).first()
            if item is None:
                errors.append(f"{item_id}: 条目不存在")
                continue

            if not args.dry_run:
                item.expected = expected
                item.materials = materials
                item.label_status = "human" if expected else "pending"
                item.annotator = args.annotator if expected else ""
            stats[expected or "empty"] += 1

        if not args.dry_run:
            db.commit()

    print(f"处理 {len(rows)} 行；写入 {dict(stats)}")
    if errors:
        print(f"跳过 {len(errors)} 行：")
        for message in errors[:20]:
            print(f"  - {message}")
    if args.dry_run:
        print("dry-run：未写入数据库")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
