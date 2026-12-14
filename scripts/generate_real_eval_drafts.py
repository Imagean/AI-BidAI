"""为真实招标要求生成"模拟企业资料 + 分层判定"草稿（ai_draft，需人工抽查确认）。

背景：标注者通常没有真实企业证书/合同材料。评测判定需要的是"给定资料面 → 期望结论"，
因此资料面可以构造，但必须与目标判定自洽。本脚本按 6 类 × 每类 5 条 × 4 判定 分层生成：
  pass        资料完整满足
  partial     资料存在但缺关键要素
  fail        资料明确不满足
  insufficient 未提供材料

生成结果写入 real_eval_item，label_status='ai_draft'，不覆盖 human 标注；
人工在「真实评测标注」页面抽查后保存即可转为 human。

用法：
    python scripts/generate_real_eval_drafts.py
    python scripts/generate_real_eval_drafts.py --no-llm        # 纯模板，秒出
    python scripts/generate_real_eval_drafts.py --workers 4 --limit 20
"""
import argparse
import json
import os
import sqlite3
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "bid-app" / "bid.db"
GATEWAY = "http://127.0.0.1:8004"
CATEGORIES = ("qualification", "performance", "finance", "tech", "score", "formal")
TARGETS = ("pass", "partial", "fail", "insufficient")

PROMPT = """你在为招投标符合性评测构造“企业资料面”。给定一条真实招标要求和目标判定，请写一段自洽的企业资料描述。

目标判定：{target}
判定要求：
- pass：资料完整满足所有可核验条件（证书名称/等级/有效期/金额/年限/签章齐全）；
- partial：资料存在，但缺少一个关键要素（如缺有效期、缺合同金额、缺签章页），因此只能部分符合；
- fail：资料明确不满足（证书过期/等级不足/金额未达门槛/无对应证书），不得写成满足。

写作要求：
1. 用“我方”表述，不出现真实公司名；
2. 80~180 字，数值合理，与要求中的条件逐项对应；
3. 只输出 JSON：{{"materials":"资料描述","why":"一句话说明为何判 {target}"}}

招标要求：{content}
所属项目：{title}
"""


def _targets_for(items: list[sqlite3.Row]) -> dict[str, str]:
    """每个类别内按 5 条一组循环 4 类判定，保证 6×5×4 分层。"""
    assigned = {}
    by_cat = defaultdict(list)
    for row in items:
        by_cat[row["category"]].append(row["item_id"])
    for cat, ids in by_cat.items():
        for i, item_id in enumerate(sorted(ids)):
            assigned[item_id] = TARGETS[(i // 5) % len(TARGETS)]
    return assigned


def _fallback(target: str, content: str) -> str:
    text = content[:60]
    if target == "pass":
        return f"我方已提供与本条要求对应的完整证明材料：{text}；证书/合同/验收文件齐全，均在有效期内，金额与期限满足要求。"
    if target == "partial":
        return f"我方已提供部分材料：{text}；但缺少有效期、合同金额或签章页等关键要素，暂无法完整核验。"
    if target == "fail":
        return f"我方现有材料不满足本条要求：{text}；对应证书已过期、等级不足或金额未达门槛。"
    return "未提供与本条要求相关的企业材料。"


def _generate(target: str, content: str, title: str, gateway: str) -> tuple[str, str]:
    if target == "insufficient":
        return _fallback(target, content), "未提供材料"
    try:
        prompt = PROMPT.format(target=target, content=content, title=title)
        resp = httpx.post(
            f"{gateway}/llm/chat",
            json={"messages": [{"role": "user", "content": prompt}], "temperature": 0.2},
            headers={"X-API-Key": os.environ["GATEWAY_API_KEY"]} if os.environ.get("GATEWAY_API_KEY") else None,
            timeout=120,
        )
        resp.raise_for_status()
        raw = resp.json()["data"]["content"]
        start, end = raw.find("{"), raw.rfind("}")
        if 0 <= start < end:
            obj = json.loads(raw[start:end + 1])
            materials = str(obj.get("materials", "")).strip()
            if len(materials) >= 10:
                return materials[:1000], str(obj.get("why", ""))[:100]
    except Exception as exc:  # noqa: BLE001
        print(f"  [llm回退] {exc}", flush=True)
    return _fallback(target, content), "模板回退"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(DB_PATH))
    ap.add_argument("--gateway", default=GATEWAY)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--no-llm", action="store_true", help="只用模板，不调用 LLM")
    args = ap.parse_args()

    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "select item_id,category,content,source_title from real_eval_item "
            "where label_status != 'human' order by category,item_id"
        ).fetchall()
    finally:
        conn.close()
    if args.limit:
        rows = rows[: args.limit]
    if not rows:
        print("没有待生成的条目（已全部人工标注）。")
        return 0

    targets = _targets_for(rows)
    print(f"待生成 {len(rows)} 条；目标分布：{dict(Counter(targets.values()))}", flush=True)

    results: dict[str, tuple[str, str, str]] = {}
    if args.no_llm:
        for row in rows:
            target = targets[row["item_id"]]
            results[row["item_id"]] = (target, _fallback(target, row["content"]), "模板")
    else:
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            futures = {
                pool.submit(_generate, targets[r["item_id"]], r["content"], r["source_title"], args.gateway): r
                for r in rows
            }
            for done, future in enumerate(as_completed(futures), 1):
                row = futures[future]
                target = targets[row["item_id"]]
                try:
                    materials, why = future.result()
                except Exception:  # noqa: BLE001
                    materials, why = _fallback(target, row["content"]), "异常回退"
                results[row["item_id"]] = (target, materials, why)
                print(f"  [{done}/{len(rows)}] {row['item_id']} → {target}", flush=True)

    conn = sqlite3.connect(args.db)
    try:
        for item_id, (target, materials, _why) in results.items():
            conn.execute(
                "update real_eval_item set expected=?, materials=?, label_status='ai_draft', "
                "annotator='ai-draft', updated_at=datetime('now') where item_id=?",
                (target, materials, item_id),
            )
        conn.commit()
    finally:
        conn.close()

    print(f"\n已写入 {len(results)} 条 AI 草稿；分布：{dict(Counter(v[0] for v in results.values()))}")
    print("下一步：打开「真实评测标注」页面抽查，保存即转为人工标注（human）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
