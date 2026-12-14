"""真实招标文件抽取评测：LLM 抽取候选 vs 人工确认 gold（≥30 份文件）。

- gold：bid-app/bid.db 的 real_eval_item（label_status=human）
- 预测：data/real/tender_candidates*.jsonl（LLM 从真实招标文本抽取的候选要求）
- 口径：gold 内容与任一预测互相包含即命中；未标注预测按未命中计（precision 为保守下界）

用法：
    python scripts/build_extract_gold.py
    python scripts/eval_extract_real.py
"""
import json
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "bid-app" / "bid.db"
REAL = ROOT / "data" / "real"
OUT = ROOT / "docs" / "eval"


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _load_gold() -> list[dict]:
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "select item_id, category, content, source_doc_id from real_eval_item "
        "where label_status='human' and expected != '' and content != ''"
    ).fetchall()
    conn.close()
    return [
        {
            "id": r["item_id"],
            "doc_id": int(r["source_doc_id"]),
            "category": r["category"],
            "content": r["content"],
        }
        for r in rows
        if r["source_doc_id"]
    ]


def _load_preds() -> dict[int, list[dict]]:
    preds: dict[int, list[dict]] = defaultdict(list)
    seen: set[tuple[int, str]] = set()
    for path in sorted(REAL.glob("tender_candidates*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            doc_id = int(row.get("source_doc_id") or 0)
            content = _norm(row.get("content"))
            if not doc_id or len(content) < 8:
                continue
            key = (doc_id, content[:40])
            if key in seen:
                continue
            seen.add(key)
            preds[doc_id].append({"content": content, "category": row.get("category", "")})
    return preds


def main() -> int:
    gold = _load_gold()
    preds = _load_preds()
    docs = sorted({g["doc_id"] for g in gold} & set(preds))
    if len(docs) < 30:
        print(f"覆盖文件 {len(docs)} 份，少于 30 份；请先补标注/候选抽取")
        return 1

    gold_by_doc: dict[int, list[dict]] = defaultdict(list)
    for g in gold:
        if g["doc_id"] in docs:
            gold_by_doc[g["doc_id"]].append(g)

    matched = 0
    total_gold = sum(len(v) for v in gold_by_doc.values())
    total_pred = sum(len(preds[d]) for d in docs)
    per_cat = Counter()
    per_cat_total = Counter()
    per_doc = []
    for doc_id in docs:
        hits = 0
        pred_contents = [p["content"] for p in preds[doc_id]]
        for g in gold_by_doc[doc_id]:
            key = _norm(g["content"])
            per_cat_total[g["category"]] += 1
            if any(key in p or (len(p) >= 8 and p in key) for p in pred_contents):
                hits += 1
                matched += 1
                per_cat[g["category"]] += 1
        per_doc.append(
            {
                "doc_id": doc_id,
                "gold": len(gold_by_doc[doc_id]),
                "predicted": len(preds[doc_id]),
                "matched": hits,
                "recall": round(hits / len(gold_by_doc[doc_id]), 4),
            }
        )

    recall = round(matched / total_gold, 4) if total_gold else 0.0
    precision = round(matched / total_pred, 4) if total_pred else 0.0
    f1 = round(2 * precision * recall / (precision + recall), 4) if precision + recall else 0.0
    result = {
        "docs": len(docs),
        "gold_items": total_gold,
        "predicted_items": total_pred,
        "matched": matched,
        "recall": recall,
        "precision_lower_bound": precision,
        "f1_lower_bound": f1,
        "per_category_recall": {
            cat: {"matched": per_cat[cat], "total": per_cat_total[cat], "recall": round(per_cat[cat] / per_cat_total[cat], 4)}
            for cat in sorted(per_cat_total)
        },
        "per_doc": per_doc,
        "note": "未标注预测按未命中计，precision 为保守下界；recall 是主验收指标",
    }
    OUT.mkdir(parents=True, exist_ok=True)
    out = OUT / f"extract_real_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"文件 {len(docs)} 份 / gold {total_gold} 条 / 预测 {total_pred} 条")
    print(f"召回率 {recall}（{matched}/{total_gold}）  保守 precision {precision}  F1 {f1}")
    for cat, v in result["per_category_recall"].items():
        print(f"  - {cat}: {v['recall']}（{v['matched']}/{v['total']}）")
    print(f"报告：{out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
