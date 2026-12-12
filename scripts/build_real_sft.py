"""用真实标注数据构建重训数据集（分层留出 + 合成数据混合）。

- 从 real_eval_item 读取人工确认的 120 条；
- 按 (category, expected) 分层，每格留 1 条做 holdout（约 24 条），其余做训练；
- 训练集重复 --repeat 次以提升真实样本权重；
- 混入 --synthetic 条 v4 合成训练样本，缓解灾难性遗忘；
- 输出：
    training/data/sft_real_train.jsonl
    training/data/sft_real_val.jsonl
    data/eval/real_holdout_24.jsonl
"""
import argparse
import json
import random
import sqlite3
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "bid-app" / "bid.db"
V4_TRAIN = ROOT / "training" / "data" / "sft_v4_train.jsonl"
OUT_DIR = ROOT / "training" / "data"
EVAL_DIR = ROOT / "data" / "eval"

SYSTEM = (
    "你是招投标符合性审查专家。依据给定资料判定要求是否满足，verdict 只能取 pass/partial/fail/insufficient，"
    "禁止臆测资料。只输出 JSON: {\"verdict\": \"...\", \"reason\": \"80字内\"}"
)
REASONS = {
    "pass": "企业资料可完整覆盖该要求，证据有效。",
    "partial": "企业资料部分覆盖该要求，仍存在需补充或澄清的缺口。",
    "fail": "企业资料明确不满足该要求。",
    "insufficient": "现有企业资料不足以判断该要求。",
}


def _messages(content: str, materials: str, expected: str) -> dict:
    assistant = json.dumps(
        {"verdict": expected, "reason": REASONS.get(expected, "")}, ensure_ascii=False
    )
    return {
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"投标要求：{content}\n{materials}"},
            {"role": "assistant", "content": assistant},
        ]
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="构建真实标注重训数据集")
    parser.add_argument("--repeat", type=int, default=5, help="真实训练样本重复次数")
    parser.add_argument("--synthetic", type=int, default=600, help="混入的 v4 合成样本数")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "select * from real_eval_item where label_status='human' and expected != '' order by item_id"
    ).fetchall()
    conn.close()
    print(f"真实标注 {len(rows)} 条")

    groups: dict[tuple[str, str], list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        groups[(row["category"], row["expected"])].append(row)

    train_rows, holdout_rows = [], []
    for key in sorted(groups):
        items = sorted(groups[key], key=lambda r: r["item_id"])
        holdout_rows.append(items[-1])
        train_rows.extend(items[:-1])

    random.Random(args.seed).shuffle(train_rows)
    real_train = []
    for _ in range(max(1, args.repeat)):
        for row in train_rows:
            real_train.append(_messages(row["content"], row["materials"] or "", row["expected"]))

    synthetic = []
    if args.synthetic > 0 and V4_TRAIN.exists():
        pool = [json.loads(line) for line in V4_TRAIN.read_text(encoding="utf-8").splitlines() if line.strip()]
        random.Random(args.seed).shuffle(pool)
        synthetic = pool[: args.synthetic]

    train_data = real_train + synthetic
    random.Random(args.seed).shuffle(train_data)
    val_data = [_messages(r["content"], r["materials"] or "", r["expected"]) for r in holdout_rows]
    holdout_eval = [
        {
            "id": r["item_id"],
            "category": r["category"],
            "content": r["content"],
            "materials": r["materials"] or "",
            "expected": r["expected"],
        }
        for r in holdout_rows
    ]

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    EVAL_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "sft_real_train.jsonl").write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in train_data) + "\n", encoding="utf-8"
    )
    (OUT_DIR / "sft_real_val.jsonl").write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in val_data) + "\n", encoding="utf-8"
    )
    (EVAL_DIR / "real_holdout_24.jsonl").write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in holdout_eval) + "\n", encoding="utf-8"
    )

    print(f"训练集 {len(train_data)} 条（真实 {len(real_train)} + 合成 {len(synthetic)}）")
    print(f"验证/留出 {len(val_data)} 条 -> data/eval/real_holdout_24.jsonl")
    print("训练文件：training/data/sft_real_train.jsonl")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
