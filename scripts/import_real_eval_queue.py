"""把真实招标标注队列导入 bid-app 的 real_eval_item 表（幂等，保留已标注内容）。

用法：
    python scripts/import_real_eval_queue.py
    python scripts/import_real_eval_queue.py --queue data/real/tender_annotation_queue.jsonl --db bid-app/bid.db

导入后可在前端「真实评测标注」页面逐条标注，或用 scripts/build_real_eval.py 导出评测集。
"""
import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_QUEUE = ROOT / "data" / "real" / "tender_annotation_queue.jsonl"
DEFAULT_DB = ROOT / "bid-app" / "bid.db"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=str(DEFAULT_QUEUE))
    ap.add_argument("--db", default=str(DEFAULT_DB))
    args = ap.parse_args()

    queue_path = Path(args.queue)
    if not queue_path.exists():
        print(f"标注队列不存在：{queue_path}，请先运行 scripts/build_tender_requirements.py")
        return 1

    db_path = Path(args.db)
    os.environ["DATABASE_URL"] = "sqlite:///" + db_path.resolve().as_posix()
    sys.path.insert(0, str(ROOT / "bid-app"))

    from app.db.session import Base, SessionLocal, engine  # noqa: E402
    from app.models import bidding, tender, user  # noqa: E402,F401 注册模型
    from app.models.bidding import RealEvalItem  # noqa: E402

    Base.metadata.create_all(bind=engine)

    rows = [json.loads(line) for line in queue_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    inserted, updated, kept = 0, 0, 0
    db = SessionLocal()
    try:
        for row in rows:
            item_id = str(row.get("id", "")).strip()
            if not item_id:
                continue
            item = db.query(RealEvalItem).filter(RealEvalItem.item_id == item_id).first()
            if item is None:
                item = RealEvalItem(
                    item_id=item_id,
                    category=row.get("category", ""),
                    content=row.get("content", ""),
                    section=row.get("section", ""),
                    source_doc_id=int(row.get("source_doc_id") or 0),
                    source_title=row.get("source_title", ""),
                    source_url=row.get("source_url", ""),
                    tender_file=row.get("tender_file", ""),
                    page_start=int(row.get("page_start") or 0),
                    page_end=int(row.get("page_end") or 0),
                    nature=row.get("nature", "normal"),
                )
                db.add(item)
                inserted += 1
                continue
            # 已存在：只补全来源信息，绝不覆盖人工标注
            item.category = row.get("category", item.category)
            item.content = row.get("content", item.content)
            item.source_title = row.get("source_title", item.source_title)
            item.source_url = row.get("source_url", item.source_url)
            item.tender_file = row.get("tender_file", item.tender_file)
            item.page_start = int(row.get("page_start") or item.page_start)
            item.page_end = int(row.get("page_end") or item.page_end)
            updated += 1
            if item.expected:
                kept += 1
        db.commit()
    finally:
        db.close()

    print(
        f"导入完成：新增 {inserted} 条，更新来源 {updated} 条（其中保留已标注 {kept} 条），队列共 {len(rows)} 条。\n"
        f"数据库：{db_path}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
