"""v6 交叉验证编排：5 折训练 + 每折评测 + 最终模型训练/测试集评测。

数据由 scripts/build_real_sft.py --cv-folds 5 --repeat 3 --synthetic-ratio 0.25 生成：
  training/data/cv/fold{i}_train.jsonl / fold{i}_val.jsonl / final_train.jsonl
  data/eval/cv_fold{i}.jsonl / cv_test.jsonl

用法：
    python scripts/run_v6_cv.py              # 全流程（已完成的步骤自动跳过）
    python scripts/run_v6_cv.py --test-only  # 只跑最终模型训练与测试集评测

结果汇总：training/output/v6_cv/summary.json
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "training" / "data" / "cv"
OUT = ROOT / "training" / "output"
LOG_DIR = OUT / "v6_cv"
INIT_ADAPTER = OUT / "qwen25-7b-bidstyle-lora-v4"
BASE = "Qwen/Qwen2.5-7B-Instruct"
RESULT_RE = re.compile(r"\[(base\(gateway\)|ft\([^\]]+\))\] 严格 ([\d.]+)（(\d+)/(\d+)）")

ENV = os.environ.copy()
ENV["HF_HUB_OFFLINE"] = "1"


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def run(cmd: list[str], log_path: Path) -> int:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "w", encoding="utf-8", errors="replace") as f:
        proc = subprocess.run(cmd, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT, env=ENV)
    return proc.returncode


def parse_result(log_path: Path) -> dict:
    text = log_path.read_text(encoding="utf-8", errors="replace")
    out = {}
    for m in RESULT_RE.finditer(text):
        key = "base" if m.group(1).startswith("base") else "ft"
        out[key] = {
            "agreement": float(m.group(2)),
            "correct": int(m.group(3)),
            "total": int(m.group(4)),
        }
    return out


def train(train_file: str, val_file: str, adapter_name: str, tag: str, max_len: int) -> Path:
    out_dir = OUT / adapter_name
    if (out_dir / "adapter_model.safetensors").exists():
        log(f"{tag}: adapter 已存在，跳过训练")
        return out_dir
    log(f"{tag}: 开始训练")
    code = run(
        [
            sys.executable, "training/finetune_qlora.py",
            "--model", BASE,
            "--data-dir", str(DATA),
            "--train-file", train_file,
            "--val-file", val_file,
            "--epochs", "1",
            "--lr", "5e-5",
            "--max-len", str(max_len),
            "--optim", "adamw_8bit",
            "--no-fp32-cast",
            "--init-adapter", str(INIT_ADAPTER),
            "--output", str(out_dir),
        ],
        LOG_DIR / f"{tag}_train.log",
    )
    if code != 0:
        raise RuntimeError(f"{tag} 训练失败，见 {LOG_DIR / f'{tag}_train.log'}")
    return out_dir


def evaluate(eval_file: str, adapter_dir: Path, tag: str) -> dict:
    log(f"{tag}: 开始评测 {eval_file}")
    log_path = LOG_DIR / f"{tag}_eval.log"
    code = run(
        [
            sys.executable, "scripts/eval_model_compare_v4.py",
            "--eval-file", eval_file,
            "--adapter", adapter_dir.name,
        ],
        log_path,
    )
    if code != 0:
        raise RuntimeError(f"{tag} 评测失败，见 {log_path}")
    result = parse_result(log_path)
    log(f"{tag}: {json.dumps(result, ensure_ascii=False)}")
    return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--test-only", action="store_true")
    ap.add_argument("--max-len", type=int, default=224, help="训练序列长度（8GB 显存建议 224）")
    args = ap.parse_args()

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    summary_path = LOG_DIR / "summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.exists() else {}
    summary.setdefault("folds", {})

    if not args.test_only:
        for i in range(1, 6):
            tag = f"fold{i}"
            done = summary["folds"].get(tag) or {}
            if done.get("base") and done.get("ft") and done["ft"].get("total"):
                log(f"{tag}: 已有完整评测，跳过")
                continue
            adapter = train(
                f"{tag}_train.jsonl", f"{tag}_val.jsonl",
                f"qwen25-7b-bidstyle-lora-v6-{tag}", tag, args.max_len,
            )
            summary["folds"][tag] = evaluate(f"data/eval/cv_{tag}.jsonl", adapter, tag)
            summary["folds"][tag]["adapter"] = adapter.name
            summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    adapter = train(
        "final_train.jsonl", "fold1_val.jsonl", "qwen25-7b-bidstyle-lora-v6", "v6-final", args.max_len
    )
    summary["test"] = evaluate("data/eval/cv_test.jsonl", adapter, "v6-final")
    summary["test"]["adapter"] = adapter.name
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"全部完成，汇总：{summary_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
