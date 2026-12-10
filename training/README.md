# 4060 微调流水线

公文/标书应答文风 SFT（QLoRA），4060 8GB 单卡可跑。

```
build_sft_dataset.py → data/*.jsonl → finetune_qlora.py → adapter →
  ├─ infer_adapter.py 本地验证
  └─ 合并导出 Ollama → scripts/eval_model_compare.py 基座vs微调对比 → eval-platform
```

## 1. 生成训练集（无需GPU）

```powershell
python training/build_sft_dataset.py
# 输出 training/data/sft_train.jsonl(~270条) + sft_val.jsonl(~30条)
# 三类任务：标书应答生成 / 判定解释(判定纪律内化) / 条款JSON分类
```

## 2. QLoRA 训练（4060 8GB 实测配置）

```powershell
pip install torch --index-url https://download.pytorch.org/whl/cu124
pip install transformers datasets peft bitsandbytes accelerate

python training/finetune_qlora.py --model Qwen/Qwen2.5-7B-Instruct --epochs 3
# 本地已有权重则 --model D:/models/qwen2.5-7b-instruct
```

配置要点（8GB 显存预算）：
- 4bit NF4 双量化（权重≈4.5GB）+ LoRA r=16 alpha=32（可训练参数≈0.6%）
- 序列 1024 / batch 1 / 梯度累积 16（等效 batch 16）
- bf16 + gradient checkpointing + paged_adamw_8bit
- completion-only loss（prompt 部分标签 -100，只学应答风格）

## 3. 验证与部署

```powershell
python training/infer_adapter.py --base Qwen/Qwen2.5-7B-Instruct --adapter training/output/qwen25-7b-bidstyle-lora
```

导出给平台用（二选一）：
- **Ollama 路线**：合并权重 → gguf（llama.cpp convert_hf_to_gguf.py + 量化 q4_k_m）→ `ollama create bidstyle-lora -f Modelfile`
- **vLLM 路线**：`vllm serve ./merged-model --port 8005`，改 `bid-app/.env` 的 LLM_BASE_URL/LLM_MODEL 指向它，全平台即切换为本地微调模型（全离线方案）

## 4. 对比评测（微调是否有效，用数据说话）

```powershell
python scripts/eval_model_compare.py            # 基座 + 微调 双跑
python scripts/eval_model_compare.py --skip-ft  # 只跑基座
```

对比口径：同一 18 条判定评测集的一致率；结果写入 eval-platform `/eval/runs`。
论文级叙事：基座负责通用理解，微调模型负责文风与判定纪律内化，两者一致率差值即微调收益。
