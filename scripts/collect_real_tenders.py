"""采集真实招标公告（CCGP）+ 详情正文/附件，写入共享 announcement 表。

用法（项目根目录）：
    python scripts/collect_real_tenders.py --keywords 信息化,系统集成 --pages 2
    python scripts/collect_real_tenders.py --keywords 软件开发 --pages 1 --download

说明：
  - 写入 bid-app 共享库 bid.db（商机雷达可直接看到），详情正文落盘到
    data-platform/storage/real_tender/ccgp/<announcement_id>/detail.txt；
  - 默认只采集招标公告（bidType=1），并过滤结果/中标/更正类标题；
  - 礼貌抓取：默认 2 秒/次，请勿调得过低。
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_PLATFORM = ROOT / "data-platform"
DEFAULT_DB = ROOT / "bid-app" / "bid.db"
STORAGE_DIR = DATA_PLATFORM / "storage"
LOG_DIR = ROOT / "data" / "real"

EXCLUDE = ["结果公告", "中标", "成交", "更正", "终止", "废标", "合同公告", "验收"]


def _sqlite_url(path: Path) -> str:
    return "sqlite:///" + path.resolve().as_posix()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default="ccgp")
    ap.add_argument("--keywords", default="信息化,系统集成")
    ap.add_argument("--pages", type=int, default=2)
    ap.add_argument("--rate", type=float, default=2.0, help="请求间隔秒数")
    ap.add_argument("--bid-type", default="1", help="CCGP 公告类型：0=全部，1=招标公告")
    ap.add_argument("--download", action="store_true", help="下载详情页附件（PDF/DOC 等）")
    ap.add_argument("--max-files", type=int, default=2)
    ap.add_argument("--db", default=str(DEFAULT_DB), help="共享 SQLite 路径")
    ap.add_argument("--no-detail", action="store_true", help="只抓列表，不抓详情正文")
    args = ap.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"[warn] 数据库不存在：{db_path}（将新建）")
    os.environ["DATABASE_URL"] = _sqlite_url(db_path)
    os.environ["STORAGE_DIR"] = str(STORAGE_DIR)
    sys.path.insert(0, str(DATA_PLATFORM))

    from app.crawler import service  # noqa: E402 需在设置环境变量后导入
    from app.crawler.ccgp import CcgpAdapter  # noqa: E402,F401 注册适配器
    from app.crawler.ggzy import GgzyAdapter  # noqa: E402,F401
    from app.crawler.generic import GenericAdapter  # noqa: E402,F401

    keywords = [k.strip() for k in args.keywords.split(",") if k.strip()]
    runs = []
    for kw in keywords:
        print(f"\n== 采集「{kw}」 {args.pages} 页 ==")
        try:
            result = service.run_crawl(
                args.source,
                kw,
                pages=args.pages,
                rate_limit_seconds=args.rate,
                with_detail=not args.no_detail,
                download_files=args.download,
                max_files_per_item=args.max_files,
                exclude_keywords=EXCLUDE,
                bid_type=args.bid_type,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[失败] {kw}: {exc}")
            runs.append({"keyword": kw, "error": str(exc)})
            continue
        runs.append(result)
        print(
            f"found={result['found']} imported={result['imported']} dup={result['duplicates']} "
            f"skipped={result['skipped']} detail={result['detail_fetched']} files={result['files_downloaded']}"
        )
        for err in result["errors"] + result["file_errors"]:
            print("  !", err)
        time.sleep(args.rate)

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / f"crawl_log_{time.strftime('%Y%m%d_%H%M%S')}.json"
    log_path.write_text(
        json.dumps(
            {
                "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "source": args.source,
                "keywords": keywords,
                "pages": args.pages,
                "db": str(db_path),
                "runs": runs,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    total_imported = sum(r.get("imported", 0) for r in runs)
    total_files = sum(r.get("files_downloaded", 0) for r in runs)
    print(f"\n合计新增公告 {total_imported} 条，下载附件 {total_files} 个；日志：{log_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
