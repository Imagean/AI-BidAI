"""合并 LoRA adapter 到基座模型，输出可导入 Ollama 的完整模型目录。

用法：python training/merge_adapter.py
"""
from pathlib import Path

import torch
from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer

BASE = "Qwen/Qwen2.5-7B-Instruct"
ADAPTER = Path(__file__).parent / "output" / "qwen25-7b-bidstyle-lora"
OUT = Path(__file__).parent / "output" / "qwen25-7b-bidstyle-merged"


def main() -> None:
    print("加载基座（CPU fp16，约15GB内存）...")
    model = AutoModelForCausalLM.from_pretrained(
        BASE, torch_dtype=torch.float16, device_map="cpu", trust_remote_code=True
    )
    model = PeftModel.from_pretrained(model, ADAPTER)
    print("合并权重...")
    model = model.merge_and_unload()

    OUT.mkdir(parents=True, exist_ok=True)
    print(f"保存到 {OUT} ...")
    model.save_pretrained(OUT, safe_serialization=True)
    tokenizer = AutoTokenizer.from_pretrained(BASE, trust_remote_code=True)
    tokenizer.save_pretrained(OUT)
    print("完成。下一步: ollama create bidstyle-lora -f training/Modelfile")


if __name__ == "__main__":
    main()
