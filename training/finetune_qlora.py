"""QLoRA 微调脚本（4060 8GB 配置）。

基座：Qwen2.5-7B-Instruct（本地路径或 HF 名）
方法：4bit NF4 量化 + LoRA(r=16, alpha=32) + 梯度检查点 + paged_adamw_8bit
显存预算：权重 ~4.5GB + LoRA/优化器/激活 ≈ 7GB，8GB 卡可跑（序列长度 1024）

用法：
    python training/finetune_qlora.py --model Qwen/Qwen2.5-7B-Instruct
    python training/finetune_qlora.py --model D:/models/qwen2.5-7b-instruct --epochs 3
输出：training/output/qwen25-7b-bidstyle-lora/（adapter_model.safetensors + tokenizer）
"""
import argparse
import json
import os
from pathlib import Path

# 必须在 import torch / 初始化 CUDA 之前设置：减少显存碎片（8GB 卡 + Windows WDDM 场景）
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")

import torch  # noqa: E402
from datasets import Dataset
from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
from transformers import (
    AutoModelForCausalLM,
    AutoTokenizer,
    BitsAndBytesConfig,
    TrainingArguments,
    Trainer,
)

LORA_TARGETS = ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]
MAX_LEN = 768  # 8GB 显存安全值（原 1024；可用 --max-len 覆盖）


def load_jsonl(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def tokenize_fn(tokenizer, max_len: int = MAX_LEN):
    def _fn(batch):
        input_ids_list, labels_list = [], []
        for messages in batch["messages"]:
            # prompt 部分（system+user）与 completion 部分（最后一条 assistant）
            prompt = tokenizer.apply_chat_template(
                messages[:-1], tokenize=False, add_generation_prompt=True
            )
            full = tokenizer.apply_chat_template(
                messages[:-1] + [{"role": "assistant", "content": messages[-1]["content"]}],
                tokenize=False,
            )
            p_ids = tokenizer(prompt, add_special_tokens=False)["input_ids"]
            f_ids = tokenizer(full, add_special_tokens=False)["input_ids"][:max_len]
            # completion-only loss：prompt 部分标签置 -100
            labels = [-100] * min(len(p_ids), len(f_ids)) + f_ids[len(p_ids):]
            input_ids_list.append(f_ids)
            labels_list.append(labels)
        return {"input_ids": input_ids_list, "labels": labels_list}

    return _fn


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="Qwen/Qwen2.5-7B-Instruct", help="基座模型路径或HF名")
    ap.add_argument("--data-dir", default=str(Path(__file__).parent / "data"))
    ap.add_argument("--train-file", default="sft_train.jsonl")
    ap.add_argument("--val-file", default="sft_val.jsonl")
    ap.add_argument("--output", default=str(Path(__file__).parent / "output" / "qwen25-7b-bidstyle-lora"))
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--max-len", type=int, default=MAX_LEN)
    ap.add_argument("--init-adapter", default="", help="从已有 LoRA adapter 继续训练")
    ap.add_argument("--optim", default="adamw_torch", help="优化器：adamw_torch / adamw_8bit / paged_adamw_8bit")
    ap.add_argument("--max-steps", type=int, default=-1, help=">0 时覆盖 epochs，用于冒烟测试")
    ap.add_argument(
        "--no-fp32-cast", action="store_true",
        help="跳过 prepare_model_for_kbit_training 的 fp16/bf16→fp32 转换（显存紧张时使用）",
    )
    args = ap.parse_args()

    tokenizer = AutoTokenizer.from_pretrained(args.model, trust_remote_code=True)
    tokenizer.pad_token = tokenizer.pad_token or tokenizer.eos_token

    bnb = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_compute_dtype=torch.bfloat16,
        bnb_4bit_use_double_quant=True,
    )
    model = AutoModelForCausalLM.from_pretrained(
        args.model,
        quantization_config=bnb,
        device_map="auto",
        torch_dtype=torch.bfloat16,
        trust_remote_code=True,
    )
    if args.no_fp32_cast:
        # 8GB 卡 + 桌面占用较高时，fp32 转换会超出显存并触发 WDDM 换页卡死
        for param in model.parameters():
            param.requires_grad = False
        model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
        model.enable_input_require_grads()
        model.config.use_cache = False
    else:
        model = prepare_model_for_kbit_training(model)
        model.gradient_checkpointing_enable()
        model.enable_input_require_grads()

    lora = LoraConfig(
        r=16, lora_alpha=32, lora_dropout=0.05, target_modules=LORA_TARGETS,
        task_type="CAUSAL_LM",
    )
    if args.init_adapter:
        from peft import PeftModel

        model = PeftModel.from_pretrained(model, args.init_adapter, is_trainable=True)
    else:
        model = get_peft_model(model, lora)
    model.print_trainable_parameters()

    ds = Dataset.from_list(load_jsonl(Path(args.data_dir) / args.train_file))
    val = Dataset.from_list(load_jsonl(Path(args.data_dir) / args.val_file))
    ds = ds.map(tokenize_fn(tokenizer, args.max_len), batched=True, remove_columns=ds.column_names)
    val = val.map(tokenize_fn(tokenizer, args.max_len), batched=True, remove_columns=val.column_names)

    targs = TrainingArguments(
        output_dir=args.output,
        num_train_epochs=args.epochs,
        max_steps=args.max_steps,
        per_device_train_batch_size=1,
        gradient_accumulation_steps=16,
        per_device_eval_batch_size=1,
        learning_rate=args.lr,
        lr_scheduler_type="cosine",
        warmup_ratio=0.1,
        bf16=True,
        logging_steps=1,  # 逐步打印，便于崩溃前定位
        eval_strategy="no",  # 训练中不做 eval（省显存；验证 loss 用 eval_val_loss.py）
        save_strategy="epoch",
        save_total_limit=2,
        optim=args.optim,  # Windows WDDM 默认用 adamw_torch；显存紧张时可用 adamw_8bit
        report_to=[],
        seed=42,
    )
    trainer = Trainer(model=model, args=targs, train_dataset=ds, eval_dataset=val)
    trainer.train()

    model.save_pretrained(args.output)
    tokenizer.save_pretrained(args.output)
    print(f"adapter 已保存到 {args.output}")


if __name__ == "__main__":
    main()
