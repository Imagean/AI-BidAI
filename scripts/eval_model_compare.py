"""基座 vs 微调模型对比评测。

对同一判定评测样本，分别调用：
  - 基座：model-gateway（DeepSeek API）
  - 微调：本地 4bit 基座 + LoRA adapter（transformers + peft）
将两者的一致率提交 eval-platform 形成对比 run。

用法：
    python scripts/eval_model_compare.py --adapter qwen25-7b-bidstyle-lora-v6
    python scripts/eval_model_compare.py --skip-ft  # 只跑基座
"""
import argparse
import json
import os
import sys

import httpx

GATEWAY = "http://127.0.0.1:8004"
EVAL = "http://127.0.0.1:8003"
GATEWAY_HEADERS = {"X-API-Key": os.environ["GATEWAY_API_KEY"]} if os.environ.get("GATEWAY_API_KEY") else {}
EVAL_HEADERS = {"X-API-Key": os.environ["EVAL_API_KEY"]} if os.environ.get("EVAL_API_KEY") else {}
OLLAMA = "http://127.0.0.1:11434/v1"
FT_MODEL = "qwen25-7b-bidstyle-lora-v6"

sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent.parent / "bid-app" / "scripts"))
from build_evalset import GOLD  # noqa: E402

# 判定评测用的资料面（与 build_evalset 注册的资料一致）
MATERIALS = (
    "企业资料：营业执照；建筑装修装饰工程专业承包一级资质证书（一级）；安全生产许可证（未登记有效期）；"
    "业绩：市一中实验楼装修工程/市图书馆改造装修工程/市体育馆装修工程/市医院门诊楼装修工程（均800万元、2024-06签订、已验收）"
)

SYSTEM = (
    "你是招投标符合性审查专家。依据给定资料判定要求是否满足，verdict 只能取 pass/partial/fail/insufficient，"
    "禁止臆测资料。只输出 JSON: {\"verdict\": \"...\", \"reason\": \"80字内\"}"
)


_FT_MODEL = None  # 本地微调模型懒加载缓存


def ask_local(req: str, adapter_name: str) -> str | None:
    """本地 transformers 推理：4bit基座 + LoRA adapter（无需 Ollama/GGUF）。"""
    global _FT_MODEL
    import pathlib

    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig

    if _FT_MODEL is None:
        base = "Qwen/Qwen2.5-7B-Instruct"
        adapter = pathlib.Path(__file__).parent.parent / "training" / "output" / adapter_name
        tok = AutoTokenizer.from_pretrained(base, trust_remote_code=True)
        bnb = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_compute_dtype=torch.bfloat16)
        model = AutoModelForCausalLM.from_pretrained(
            base, quantization_config=bnb, device_map="auto", trust_remote_code=True
        )
        model = PeftModel.from_pretrained(model, adapter)
        model.eval()
        _FT_MODEL = (tok, model)

    tok, model = _FT_MODEL
    text = tok.apply_chat_template(
        [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"投标要求：{req}\n{MATERIALS}"},
        ],
        tokenize=False,
        add_generation_prompt=True,
    )
    ids = tok(text, return_tensors="pt").to(model.device)
    out = model.generate(**ids, max_new_tokens=120, do_sample=False)
    gen = tok.decode(out[0][ids["input_ids"].shape[1]:], skip_special_tokens=True)
    s, e = gen.find("{"), gen.rfind("}")
    data = json.loads(gen[s : e + 1]) if 0 <= s < e else {}
    v = str(data.get("verdict", "")).lower()
    return v if v in {"pass", "partial", "fail", "insufficient"} else None


def ask(target: tuple[str, str], req: str) -> str | None:
    """base 走 model-gateway(/llm/chat)；微调走 Ollama(OpenAI兼容 /chat/completions)。"""
    base_url, model = target
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"投标要求：{req}\n{MATERIALS}"},
    ]
    try:
        if target[0] == "local":
            return ask_local(req, model)
        if "/v1" not in base_url:  # model-gateway 私有协议；带 /v1 走 OpenAI 兼容（Ollama/vLLM）
            r = httpx.post(f"{base_url}/llm/chat", json={"messages": messages, "temperature": 0}, headers=GATEWAY_HEADERS, timeout=120)
            r.raise_for_status()
            text = r.json()["data"]["content"]
        else:
            r = httpx.post(
                f"{base_url}/chat/completions",
                json={"model": model, "messages": messages, "temperature": 0},
                timeout=120,
            )
            r.raise_for_status()
            text = r.json()["choices"][0]["message"]["content"]
        s, e = text.find("{"), text.rfind("}")
        data = json.loads(text[s : e + 1]) if 0 <= s < e else {}
        v = str(data.get("verdict", "")).lower()
        return v if v in {"pass", "partial", "fail", "insufficient"} else None
    except Exception as exc:  # noqa: BLE001
        print(f"  调用失败({model}): {exc}")
        return None


def run_tag(target: tuple[str, str], tag: str) -> list[dict]:
    records = []
    for g in GOLD:
        actual = ask(target, g["content"])
        if actual:
            records.append({"expected_verdict": g["expected"], "actual_verdict": actual})
        print(f"  [{tag}] {g['content'][:24]} → {actual}（gold={g['expected']}）")
    return records


def main() -> int:
    ap = argparse.ArgumentParser(description="基座 vs 微调模型对比评测")
    ap.add_argument("--skip-ft", action="store_true", help="只跑基座")
    ap.add_argument("--adapter", default=FT_MODEL, help="本地 LoRA adapter 目录名")
    args = ap.parse_args()

    all_records: dict[str, list[dict]] = {"base(gateway-deepseek)": run_tag((GATEWAY, "deepseek-chat"), "基座")}
    if not args.skip_ft:
        all_records["finetuned(local-4bit)"] = run_tag(("local", args.adapter), "微调")

    with httpx.Client(timeout=60) as c:
        for tag, records in all_records.items():
            m = c.post(f"{EVAL}/eval/judge/run", json={"records": records}, headers=EVAL_HEADERS).json()["data"]["metrics"]
            print(f"[{tag}] 一致率 {m['agreement_rate']}（{m['agreed']}/{m['total']}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
