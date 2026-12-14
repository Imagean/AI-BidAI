"""验证集 loss 实测：基座裸模型 vs 基座+微调adapter。

用法：
    python training/eval_val_loss.py
    python training/eval_val_loss.py --adapter qwen25-7b-bidstyle-lora-v6
"""
import argparse
import json
from pathlib import Path

import torch
from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig

BASE = "Qwen/Qwen2.5-7B-Instruct"
ADAPTER = Path(__file__).parent / "output" / "qwen25-7b-bidstyle-lora"
DATA = Path(__file__).parent / "data" / "sft_val.jsonl"
N_SAMPLES = 12
MAX_LEN = 768


@torch.no_grad()
def avg_loss(model, tokenizer, samples, max_len: int = MAX_LEN) -> float:
    total, ntok = 0.0, 0
    for s in samples:
        msgs = s["messages"]
        prompt = tokenizer.apply_chat_template(msgs[:-1], tokenize=False, add_generation_prompt=True)
        full = tokenizer.apply_chat_template(msgs, tokenize=False)
        p_ids = tokenizer(prompt, add_special_tokens=False)["input_ids"]
        f_ids = tokenizer(full, add_special_tokens=False)["input_ids"][:max_len]
        labels = [-100] * min(len(p_ids), len(f_ids)) + f_ids[len(p_ids):]
        ids = torch.tensor([f_ids], device=model.device)
        labs = torch.tensor([labels], device=model.device)
        out = model(input_ids=ids, labels=labs)
        n = (labs != -100).sum().item()
        total += out.loss.item() * n
        ntok += n
    return total / ntok


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--adapter", default=ADAPTER.name)
    ap.add_argument("--max-len", type=int, default=MAX_LEN)
    ap.add_argument("--val-file", default="sft_val.jsonl")
    args = ap.parse_args()
    adapter = ADAPTER.parent / args.adapter
    if not adapter.exists():
        raise SystemExit(f"adapter 不存在：{adapter}")

    data_path = DATA.parent / args.val_file
    samples = [json.loads(l) for l in open(data_path, encoding="utf-8") if l.strip()][:N_SAMPLES]
    tokenizer = AutoTokenizer.from_pretrained(BASE, trust_remote_code=True)
    bnb = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_compute_dtype=torch.bfloat16)
    model = AutoModelForCausalLM.from_pretrained(BASE, quantization_config=bnb, device_map="auto", trust_remote_code=True)

    base_loss = avg_loss(model, tokenizer, samples, args.max_len)
    print(f"基座裸模型   验证集平均loss: {base_loss:.4f}")

    model = PeftModel.from_pretrained(model, adapter)
    model.eval()
    ft_loss = avg_loss(model, tokenizer, samples, args.max_len)
    print(f"基座+adapter({args.adapter}) 验证集平均loss: {ft_loss:.4f}")
    print(f"下降幅度: {(1 - ft_loss / base_loss) * 100:.1f}%")


if __name__ == "__main__":
    main()
