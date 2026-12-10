"""微调 adapter 推理验证。

用法：
    python training/infer_adapter.py --base Qwen/Qwen2.5-7B-Instruct \
        --adapter training/output/qwen25-7b-bidstyle-lora
"""
import argparse

import torch
from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig


def load_base(model_name: str):
    """8GB显存用4bit加载7B基座，避免CPU offload。"""
    try:
        bnb = BitsAndBytesConfig(
            load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_compute_dtype=torch.bfloat16
        )
        return AutoModelForCausalLM.from_pretrained(
            model_name, quantization_config=bnb, device_map="auto", trust_remote_code=True
        )
    except Exception:  # bitsandbytes 未安装时退回 bf16（可能触发 CPU offload）
        return AutoModelForCausalLM.from_pretrained(
            model_name, torch_dtype=torch.bfloat16, device_map="auto", trust_remote_code=True
        )

TEST_PROMPTS = [
    "招标要求：投标文件正本一份副本四份，密封递交",
    "招标要求：★须提供单项合同金额500万元以上的类似业绩不少于1个",
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="Qwen/Qwen2.5-7B-Instruct")
    ap.add_argument("--adapter", required=True)
    args = ap.parse_args()

    tokenizer = AutoTokenizer.from_pretrained(args.base, trust_remote_code=True)
    model = load_base(args.base)
    model = PeftModel.from_pretrained(model, args.adapter)
    model.eval()

    for prompt in TEST_PROMPTS:
        text = tokenizer.apply_chat_template(
            [
                {"role": "system", "content": "你是投标文件撰写专家。根据招标要求撰写规范应答，风格：客观、简练、逐条响应、注明证明材料索引。"},
                {"role": "user", "content": prompt},
            ],
            tokenize=False,
            add_generation_prompt=True,
        )
        ids = tokenizer(text, return_tensors="pt").to(model.device)
        out = model.generate(**ids, max_new_tokens=160, do_sample=False)
        print("=" * 60)
        print(prompt)
        print(tokenizer.decode(out[0][ids["input_ids"].shape[1]:], skip_special_tokens=True))


if __name__ == "__main__":
    main()
