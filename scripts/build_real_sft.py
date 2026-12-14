"""用真实标注数据构建重训数据集（分层留出 + 合成数据混合）。

- 从 real_eval_item 读取人工确认标注；
- 按 (category, expected) 分层，每格留 1 条做 holdout，其余做训练；
- 训练集重复 --repeat 次以提升真实样本权重；
- 混入 --synthetic 条 v4 合成训练样本，缓解灾难性遗忘；
- 输出：
    training/data/sft_real_train.jsonl
    training/data/sft_real_val.jsonl
    data/eval/real_holdout_24.jsonl

交叉验证模式（--cv-folds N）：
- 每个 (category, expected) 格先留 --test-per-cell 条做最终测试集（不参与训练/调参）；
- 剩余条目均分为 N 折，每折轮流做验证集，其余 N-1 折训练；
- 输出 training/data/cv/fold{i}_train.jsonl、fold{i}_val.jsonl、
  data/eval/cv_fold{i}.jsonl、test.jsonl、cv_summary.json。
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


def _eval_item(row: sqlite3.Row) -> dict:
    return {
        "id": row["item_id"],
        "category": row["category"],
        "content": row["content"],
        "materials": row["materials"] or "",
        "expected": row["expected"],
    }


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in rows) + ("\n" if rows else ""),
        encoding="utf-8",
    )


def _synthetic_pool(seed: int) -> list[dict]:
    if not V4_TRAIN.exists():
        return []
    pool = [json.loads(line) for line in V4_TRAIN.read_text(encoding="utf-8").splitlines() if line.strip()]
    random.Random(seed).shuffle(pool)
    return pool


def _build_train(rows: list[sqlite3.Row], repeat: int, synthetic_n: int, seed: int) -> list[dict]:
    ordered = list(rows)
    random.Random(seed).shuffle(ordered)
    data = [
        _messages(r["content"], r["materials"] or "", r["expected"])
        for _ in range(max(1, repeat))
        for r in ordered
    ]
    if synthetic_n > 0:
        data.extend(_synthetic_pool(seed)[:synthetic_n])
    random.Random(seed).shuffle(data)
    return data


def build_cv(
    rows: list[sqlite3.Row],
    folds: int,
    test_per_cell: int,
    repeat: int,
    synthetic: int,
    synthetic_ratio: float,
    seed: int,
    out_dir: Path,
    eval_dir: Path,
) -> int:
    groups: dict[tuple[str, str], list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        groups[(row["category"], row["expected"])].append(row)

    per_cell = min(len(v) for v in groups.values())
    need = test_per_cell + folds
    if per_cell < need:
        print(f"每个分层至少需要 {need} 条，当前最少 {per_cell} 条，无法构建 {folds} 折")
        return 2

    test_rows: list[sqlite3.Row] = []
    fold_rows: list[list[sqlite3.Row]] = [[] for _ in range(folds)]
    for idx, key in enumerate(sorted(groups)):
        items = sorted(groups[key], key=lambda r: r["item_id"])
        random.Random(seed + idx).shuffle(items)
        test_rows.extend(items[:test_per_cell])
        rest = items[test_per_cell:]
        for i, row in enumerate(rest):
            fold_rows[i % folds].append(row)

    summary = {
        "mode": "cross_validation",
        "source_total": len(rows),
        "folds": folds,
        "test_per_cell": test_per_cell,
        "test_total": len(test_rows),
        "folds_detail": [],
    }
    for i in range(folds):
        val_rows = fold_rows[i]
        train_rows = [r for j in range(folds) if j != i for r in fold_rows[j]]
        real_repeat = len(train_rows) * max(1, repeat)
        synthetic_n = synthetic
        if synthetic_ratio > 0:
            synthetic_n = round(real_repeat * synthetic_ratio / (1 - synthetic_ratio))
            pool_size = len(_synthetic_pool(seed))
            synthetic_n = min(synthetic_n, pool_size)
        train_data = _build_train(train_rows, repeat, synthetic_n, seed + i)
        val_data = [_messages(r["content"], r["materials"] or "", r["expected"]) for r in val_rows]

        stem = f"fold{i + 1}"
        _write_jsonl(out_dir / f"{stem}_train.jsonl", train_data)
        _write_jsonl(out_dir / f"{stem}_val.jsonl", val_data)
        _write_jsonl(eval_dir / f"cv_{stem}.jsonl", [_eval_item(r) for r in val_rows])

        info = {
            "fold": i + 1,
            "train_real": len(train_rows),
            "train_total": len(train_data),
            "synthetic": synthetic_n,
            "synthetic_ratio": round(synthetic_n / len(train_data), 4),
            "val": len(val_rows),
        }
        summary["folds_detail"].append(info)
        print(
            f"{stem}: 训练 {len(train_data)}（真实 {len(train_rows)}×{max(1, repeat)} + 合成 {synthetic_n}），"
            f"验证 {len(val_rows)}"
        )

    test_ids = {r["item_id"] for r in test_rows}
    final_rows = [r for r in rows if r["item_id"] not in test_ids]
    final_synthetic = synthetic
    if synthetic_ratio > 0:
        real_repeat = len(final_rows) * max(1, repeat)
        final_synthetic = min(
            round(real_repeat * synthetic_ratio / (1 - synthetic_ratio)), len(_synthetic_pool(seed))
        )
    final_train = _build_train(final_rows, repeat, final_synthetic, seed)
    _write_jsonl(out_dir / "final_train.jsonl", final_train)
    summary["final_train_total"] = len(final_train)
    summary["final_train_real"] = len(final_rows)
    summary["final_synthetic"] = final_synthetic
    _write_jsonl(out_dir / "test.jsonl", [_eval_item(r) for r in test_rows])
    _write_jsonl(eval_dir / "cv_test.jsonl", [_eval_item(r) for r in test_rows])
    (out_dir / "cv_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"最终测试集 {len(test_rows)} 条 / 最终训练集 {len(final_train)} 条 -> {out_dir}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="构建真实标注重训数据集")
    parser.add_argument("--repeat", type=int, default=5, help="真实训练样本重复次数")
    parser.add_argument("--synthetic", type=int, default=600, help="混入的 v4 合成样本数")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--cv-folds", type=int, default=0, help=">0 时构建交叉验证数据")
    parser.add_argument("--test-per-cell", type=int, default=5, help="每个分层的最终测试条数")
    parser.add_argument("--synthetic-ratio", type=float, default=0.0, help="交叉验证合成占比（如 0.25）")
    parser.add_argument("--cv-out-dir", default=str(OUT_DIR / "cv"))
    parser.add_argument("--eval-dir", default=str(EVAL_DIR))
    args = parser.parse_args()

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "select * from real_eval_item where label_status='human' and expected != '' order by item_id"
    ).fetchall()
    conn.close()
    print(f"真实标注 {len(rows)} 条")

    if args.cv_folds > 0:
        return build_cv(
            list(rows),
            args.cv_folds,
            args.test_per_cell,
            args.repeat,
            args.synthetic,
            args.synthetic_ratio,
            args.seed,
            Path(args.cv_out_dir),
            Path(args.eval_dir),
        )

    groups: dict[tuple[str, str], list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        groups[(row["category"], row["expected"])].append(row)

    train_rows, holdout_rows = [], []
    for key in sorted(groups):
        items = sorted(groups[key], key=lambda r: r["item_id"])
        holdout_rows.append(items[-1])
        train_rows.extend(items[:-1])

    train_data = _build_train(train_rows, args.repeat, args.synthetic, args.seed)
    val_data = [_messages(r["content"], r["materials"] or "", r["expected"]) for r in holdout_rows]
    holdout_eval = [_eval_item(r) for r in holdout_rows]

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    EVAL_DIR.mkdir(parents=True, exist_ok=True)
    _write_jsonl(OUT_DIR / "sft_real_train.jsonl", train_data)
    _write_jsonl(OUT_DIR / "sft_real_val.jsonl", val_data)
    _write_jsonl(EVAL_DIR / "real_holdout_24.jsonl", holdout_eval)

    print(f"训练集 {len(train_data)} 条（真实 {len(train_rows)}×{args.repeat} + 合成 {args.synthetic}）")
    print(f"验证/留出 {len(val_data)} 条 -> data/eval/real_holdout_24.jsonl")
    print("训练文件：training/data/sft_real_train.jsonl")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
