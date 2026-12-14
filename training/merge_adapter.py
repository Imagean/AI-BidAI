"""合并 LoRA adapter 到基座模型，输出可导入 Ollama / vLLM 的完整模型目录。

用法：
    python training/merge_adapter.py
    python training/merge_adapter.py --adapter training/output/qwen25-7b-bidstyle-lora-v6 \
        --out training/output/qwen25-7b-bidstyle-v6-merged
"""
import argparse
from pathlib import Path

import torch
from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer

ROOT = Path(__file__).resolve().parent
BASE = "Qwen/Qwen2.5-7B-Instruct"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=BASE)
    ap.add_argument("--adapter", default=str(ROOT / "output" / "qwen25-7b-bidstyle-lora-v6"))
    ap.add_argument("--out", default=str(ROOT / "output" / "qwen25-7b-bidstyle-v6-merged"))
    ap.add_argument("--dtype", default="float16", choices=["float16", "bfloat16"])
    args = ap.parse_args()

    dtype = torch.float16 if args.dtype == "float16" else torch.bfloat16
    print(f"加载基座（CPU {args.dtype}，约 15GB 内存）...")
    model = AutoModelForCausalLM.from_pretrained(
        args.base, torch_dtype=dtype, device_map="cpu", trust_remote_code=True
    )
    model = PeftModel.from_pretrained(model, args.adapter)
    print("合并权重...")
    model = model.merge_and_unload()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    print(f"保存到 {out} ...")
    model.save_pretrained(out, safe_serialization=True)
    tokenizer = AutoTokenizer.from_pretrained(args.base, trust_remote_code=True)
    tokenizer.save_pretrained(out)
    print("完成。下一步: ollama create <name> -f training/Modelfile")


if __name__ == "__main__":
    main()
