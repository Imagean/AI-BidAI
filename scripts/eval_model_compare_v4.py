"""v4 判定评测：120 条分层样本（6 类别 × 4 verdict），基座 vs 本地 adapter。

相比旧脚本：
  - 每条样本自带资料面（data/eval/v4_judge_eval.jsonl）
  - 严格口径：解析失败计为 invalid 且算错；同时给出 parsed 口径
  - 输出分类别一致率与混淆矩阵，并写入 eval-platform

用法：
    python scripts/eval_model_compare_v4.py --adapter=qwen25-7b-bidstyle-lora-v3
    python scripts/eval_model_compare_v4.py --adapter=... --skip-base --limit 20
"""
import argparse
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
GATEWAY = "http://127.0.0.1:8004"
EVAL = "http://127.0.0.1:8003"
GATEWAY_HEADERS = {"X-API-Key": os.environ["GATEWAY_API_KEY"]} if os.environ.get("GATEWAY_API_KEY") else {}
EVAL_HEADERS = {"X-API-Key": os.environ["EVAL_API_KEY"]} if os.environ.get("EVAL_API_KEY") else {}
BASE_MODEL = "Qwen/Qwen2.5-7B-Instruct"
VERDICTS = ("pass", "partial", "fail", "insufficient")

SYSTEM = (
    "你是招投标符合性审查专家。依据给定资料判定要求是否满足，verdict 只能取 pass/partial/fail/insufficient，"
    "禁止臆测资料。只输出 JSON: {\"verdict\": \"...\", \"reason\": \"80字内\"}"
)

_FT = None


def _extract_verdict(text: str) -> str | None:
    """JSON 优先，失败退化为正则；仍失败返回 None（严格口径计错）。"""
    if not text:
        return None
    s, e = text.find("{"), text.rfind("}")
    if 0 <= s < e:
        try:
            v = str(json.loads(text[s:e + 1]).get("verdict", "")).lower()
            if v in VERDICTS:
                return v
        except (ValueError, TypeError):
            pass
    low = text.lower()
    for v in VERDICTS:
        if f'"{v}"' in low or f"verdict: {v}" in low or f"verdict：{v}" in low:
            return v
    return None


def ask_base(item: dict) -> str | None:
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": f"投标要求：{item['content']}\n{item['materials']}"}]
    try:
        r = httpx.post(f"{GATEWAY}/llm/chat", json={"messages": messages, "temperature": 0}, headers=GATEWAY_HEADERS, timeout=120)
        r.raise_for_status()
        return _extract_verdict(r.json()["data"]["content"])
    except Exception as exc:  # noqa: BLE001
        print(f"  基座调用失败：{exc}")
        return None


def ask_local(item: dict, adapter: str) -> str | None:
    global _FT
    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig

    if _FT is None:
        tok = AutoTokenizer.from_pretrained(BASE_MODEL, trust_remote_code=True)
        bnb = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_compute_dtype=torch.bfloat16)
        model = AutoModelForCausalLM.from_pretrained(
            BASE_MODEL, quantization_config=bnb, device_map="auto", trust_remote_code=True
        )
        model = PeftModel.from_pretrained(model, ROOT / "training" / "output" / adapter)
        model.eval()
        _FT = (tok, model)
    tok, model = _FT
    text = tok.apply_chat_template(
        [{"role": "system", "content": SYSTEM},
         {"role": "user", "content": f"投标要求：{item['content']}\n{item['materials']}"}],
        tokenize=False, add_generation_prompt=True,
    )
    ids = tok(text, return_tensors="pt").to(model.device)
    out = model.generate(**ids, max_new_tokens=160, do_sample=False)
    gen = tok.decode(out[0][ids["input_ids"].shape[1]:], skip_special_tokens=True)
    return _extract_verdict(gen)


def evaluate(items: list[dict], predictions: list[str | None], tag: str) -> dict:
    total = len(items)
    correct = sum(1 for it, p in zip(items, predictions) if p == it["expected"])
    parsed = [(it, p) for it, p in zip(items, predictions) if p]
    per_cat: dict[str, dict] = {}
    confusion: dict[str, Counter] = {}
    for it, p in zip(items, predictions):
        c = per_cat.setdefault(it["category"], {"total": 0, "correct": 0})
        c["total"] += 1
        c["correct"] += 1 if p == it["expected"] else 0
        confusion.setdefault(it["expected"], Counter())[p or "invalid"] += 1
    return {
        "tag": tag,
        "total": total,
        "correct": correct,
        "agreement": round(correct / total, 4) if total else 0.0,
        "parsed_total": len(parsed),
        "parsed_correct": sum(1 for it, p in parsed if p == it["expected"]),
        "parsed_agreement": round(sum(1 for it, p in parsed if p == it["expected"]) / len(parsed), 4) if parsed else 0.0,
        "invalid": total - len(parsed),
        "per_category": {k: {**v, "agreement": round(v["correct"] / v["total"], 4)} for k, v in per_cat.items()},
        "confusion": {k: dict(v) for k, v in confusion.items()},
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval-file", default=str(ROOT / "data" / "eval" / "v4_judge_eval.jsonl"))
    ap.add_argument("--adapter", default="qwen25-7b-bidstyle-lora-v3")
    ap.add_argument("--skip-base", action="store_true")
    ap.add_argument("--skip-ft", action="store_true", help="只评基座（用于补跑失败/缺失的基座结果）")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    if args.skip_base and args.skip_ft:
        print("--skip-base 与 --skip-ft 不能同时使用")
        return 2

    items = [json.loads(l) for l in open(args.eval_file, encoding="utf-8") if l.strip()]
    if args.limit:
        items = items[: args.limit]
    print(f"评测样本 {len(items)} 条；adapter={args.adapter}")

    results = []
    if not args.skip_base:
        preds = []
        for i, it in enumerate(items, 1):
            p = ask_base(it)
            preds.append(p)
            print(f"  [base {i}/{len(items)}] {it['content'][:26]} → {p}（gold={it['expected']}）")
        results.append(evaluate(items, preds, "base(gateway)"))
        base_preds = preds
    else:
        base_preds = None

    ft_preds = []
    if not args.skip_ft:
        for i, it in enumerate(items, 1):
            p = ask_local(it, args.adapter)
            ft_preds.append(p)
            print(f"  [ft {i}/{len(items)}] {it['content'][:26]} → {p}（gold={it['expected']}）")
        results.append(evaluate(items, ft_preds, f"ft({args.adapter})"))
    else:
        ft_preds = None

    for res in results:
        print(f"\n[{res['tag']}] 严格 {res['agreement']}（{res['correct']}/{res['total']}）"
              f" / 可解析 {res['parsed_agreement']}（{res['parsed_correct']}/{res['parsed_total']}）"
              f" / 无效 {res['invalid']}")
        for cat, v in res["per_category"].items():
            print(f"   - {cat}: {v['agreement']}（{v['correct']}/{v['total']}）")

    # 提交评测中台（invalid 记为错误，与严格口径一致）
    try:
        pairs = []
        if base_preds is not None:
            pairs.append((results[0], base_preds))
        if ft_preds is not None:
            pairs.append((results[-1], ft_preds))
        with httpx.Client(timeout=60) as c:
            for res, preds in pairs:
                records = [{"expected_verdict": it["expected"], "actual_verdict": p or "invalid"}
                           for it, p in zip(items, preds)]
                m = c.post(f"{EVAL}/eval/judge/run", json={"records": records}, headers=EVAL_HEADERS).json()["data"]["metrics"]
                print(f"[eval-platform] {res['tag']} 一致率 {m['agreement_rate']}（{m['agreed']}/{m['total']}）")
    except Exception as exc:  # noqa: BLE001
        print(f"评测中台提交失败（不影响本地报告）：{exc}")

    out_dir = ROOT / "docs" / "eval"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"v4_judge_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps({"eval_file": args.eval_file, "adapter": args.adapter,
                               "results": results}, ensure_ascii=False, indent=2), "utf-8")
    print(f"\n报告已保存：{out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
