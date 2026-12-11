"""采集 CCGP 公开中标公告，解析中标人与金额并写入 award_record。

用法：
    python scripts/collect_award_records.py --pages 2 --limit 20
    python scripts/collect_award_records.py --limit 5 --dry-run
    python scripts/collect_award_records.py --json-out data/real/award_records.json

说明：
- 仅抓取公开搜索结果与详情页，2 秒/条的默认限速；
- 目标站点可能按出口 IP 频控，可通过环境变量 CRAWLER_PROXY 配置代理；
- 默认写入本地 bid-app/bid.db（容器部署请改用平台导入接口）。
"""
import argparse
import json
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "data-platform"))

from app.crawler.ccgp import CcgpAdapter  # noqa: E402

DB_PATH = ROOT / "bid-app" / "bid.db"
WIN_RE = re.compile(
    r"(?:供应商名称|中标人名称|中标（成交）供应商名称|成交供应商名称)\s*[:：]\s*([^\s，,。；;]{2,60})"
)
AMT_RE = re.compile(
    r"(?:中标（成交）金额|总中标金额|中标金额|成交金额)\s*[:：]?\s*[￥¥]?\s*([0-9]+(?:\.[0-9]+)?)\s*(万元|元)?"
)
DATE_RE = re.compile(r"(?:公告时间|发布时间)\s*[:：]?\s*(\d{4}-\d{2}-\d{2})")


def _amount_text(number: str, unit: str | None) -> str:
    try:
        value = float(number)
    except ValueError:
        return number
    if unit == "元":
        value = value / 10000
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return f"{text}万元" if unit in ("万元", "元") else f"{text}"


def _parse_detail(text: str) -> tuple[str, str, str]:
    flat = re.sub(r"\s+", " ", text)
    winner = WIN_RE.search(flat)
    amount = AMT_RE.search(flat)
    date = DATE_RE.search(flat)
    return (
        winner.group(1).strip() if winner else "",
        _amount_text(amount.group(1), amount.group(2)) if amount else "",
        date.group(1) if date else "",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="采集公开中标公告并写入 award_record")
    parser.add_argument("--keyword", default="中标公告")
    parser.add_argument("--pages", type=int, default=2)
    parser.add_argument("--limit", type=int, default=20, help="最多写入多少条")
    parser.add_argument("--sleep", type=float, default=2.0, help="详情页请求间隔（秒）")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args()

    adapter = CcgpAdapter()
    items = []
    for page in range(1, max(1, args.pages) + 1):
        batch = adapter.fetch(args.keyword, page, timeout=20)
        items.extend([it for it in batch if ("中标" in it.title or "成交" in it.title)])
        time.sleep(max(0.5, args.sleep))
    print(f"候选中标公告 {len(items)} 条")

    records: list[dict] = []
    failures = 0
    for item in items:
        if len(records) >= args.limit:
            break
        try:
            detail = adapter.fetch_detail(item.source_url, timeout=20)
            winner, amount, detail_date = _parse_detail(detail.text)
            if not winner:
                failures += 1
                print(f"[跳过] 未解析到中标人：{item.title[:40]}")
                continue
            records.append(
                {
                    "project_name": item.title[:255],
                    "winner_name": winner[:255],
                    "amount": amount[:64],
                    "award_date": str(item.publish_date or detail_date or ""),
                    "region": item.region[:64],
                    "industry": "",
                    "source_url": item.source_url,
                }
            )
            print(f"[解析] {item.title[:36]} -> {winner} / {amount}")
        except Exception as exc:  # noqa: BLE001 单条失败继续
            failures += 1
            print(f"[失败] {item.title[:36]}：{exc}")
        time.sleep(max(0.5, args.sleep))

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"原始记录已保存：{args.json_out}")

    if args.dry_run:
        print(f"dry-run：解析 {len(records)} 条，失败 {failures} 条，未写入数据库")
        return 0

    inserted = duplicated = 0
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
    with sqlite3.connect(DB_PATH) as db:
        for record in records:
            exists = db.execute(
                "select id from award_record where project_name = ? and winner_name = ?",
                (record["project_name"], record["winner_name"]),
            ).fetchone()
            if exists:
                duplicated += 1
                continue
            db.execute(
                "insert into award_record (project_name, winner_name, amount, award_date, region, industry, created_at) "
                "values (?, ?, ?, ?, ?, ?, ?)",
                (
                    record["project_name"],
                    record["winner_name"],
                    record["amount"],
                    record["award_date"] or None,
                    record["region"],
                    record["industry"],
                    now,
                ),
            )
            inserted += 1
        db.commit()
    print(f"完成：写入 {inserted}，重复跳过 {duplicated}，解析失败 {failures}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
