"""A/B 评测：同一批样本分别走网关的云端 API 与本地模型路由，比较判定质量。

前置：
  1. 本地模型已注册到网关 local provider（LOCAL_LLM_BASE_URL / LOCAL_LLM_MODEL）
  2. 场景路由已配置，例如 PUT /routes/judge {"provider":"local","model":"bidstyle-v6"}

用法：
    python scripts/ab_gateway_eval.py
    python scripts/ab_gateway_eval.py --eval-file data/eval/cv_test.jsonl --base-scene default --local-scene judge
"""
import argparse
import json
import os
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from eval_model_compare_v4 import SYSTEM, _extract_verdict  # noqa: E402

GATEWAY = "http://127.0.0.1:8004"
EVAL = "http://127.0.0.1:8003"
GATEWAY_HEADERS = {"X-API-Key": os.environ["GATEWAY_API_KEY"]} if os.environ.get("GATEWAY_API_KEY") else {}
EVAL_HEADERS = {"X-API-Key": os.environ["EVAL_API_KEY"]} if os.environ.get("EVAL_API_KEY") else {}
VERDICTS = ("pass", "partial", "fail", "insufficient")


def ask_scene(item: dict, scene: str, timeout: float) -> tuple[str | None, dict]:
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"投标要求：{item['content']}\n{item['materials']}"},
    ]
    start = time.perf_counter()
    try:
        r = httpx.post(
            f"{GATEWAY}/llm/chat",
            json={"messages": messages, "temperature": 0, "scene": scene},
            headers=GATEWAY_HEADERS,
            timeout=timeout,
        )
        r.raise_for_status()
        data = r.json()["data"]
        return _extract_verdict(data.get("content", "")), {
            "latency_ms": int((time.perf_counter() - start) * 1000),
            "model": data.get("model", ""),
            "stub": bool(data.get("stub")),
            "fallback": bool((data.get("route") or {}).get("fallback")),
            "raw": (data.get("content") or "")[:300],
        }
    except Exception as exc:  # noqa: BLE001
        return None, {
            "latency_ms": int((time.perf_counter() - start) * 1000),
            "error": str(exc),
            "stub": False,
            "fallback": False,
        }


def summarize(items: list[dict], preds: list[str | None], metas: list[dict], tag: str) -> dict:
    total = len(items)
    correct = sum(1 for it, p in zip(items, preds) if p == it["expected"])
    parsed = [(it, p) for it, p in zip(items, preds) if p in VERDICTS]
    by_cat: dict[str, Counter] = defaultdict(Counter)
    for it, p in zip(items, preds):
        by_cat[it["category"]]["total"] += 1
        if p == it["expected"]:
            by_cat[it["category"]]["correct"] += 1
    latencies = [m["latency_ms"] for m in metas if "latency_ms" in m]
    return {
        "tag": tag,
        "total": total,
        "correct": correct,
        "agreement": round(correct / total, 4),
        "parsed_total": len(parsed),
        "parsed_agreement": round(
            sum(1 for it, p in parsed if p == it["expected"]) / len(parsed), 4
        ) if parsed else 0.0,
        "invalid": total - len(parsed),
        "stub": sum(1 for m in metas if m.get("stub")),
        "fallback": sum(1 for m in metas if m.get("fallback")),
        "errors": sum(1 for m in metas if m.get("error")),
        "latency_ms": {
            "avg": int(sum(latencies) / len(latencies)) if latencies else 0,
            "p50": sorted(latencies)[len(latencies) // 2] if latencies else 0,
            "max": max(latencies) if latencies else 0,
        },
        "per_category": {
            k: {
                "total": v["total"],
                "correct": v["correct"],
                "agreement": round(v["correct"] / v["total"], 4),
            }
            for k, v in sorted(by_cat.items())
        },
        "confusion": {},
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval-file", default=str(ROOT / "data" / "eval" / "cv_test.jsonl"))
    ap.add_argument("--base-scene", default="default")
    ap.add_argument("--local-scene", default="judge")
    ap.add_argument("--timeout", type=float, default=180)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    items = [json.loads(line) for line in open(args.eval_file, encoding="utf-8") if line.strip()]
    if args.limit:
        items = items[: args.limit]
    print(f"A/B 样本 {len(items)} 条；base_scene={args.base_scene}，local_scene={args.local_scene}", flush=True)

    base_preds, base_metas, local_preds, local_metas = [], [], [], []
    for i, it in enumerate(items, 1):
        b, bm = ask_scene(it, args.base_scene, args.timeout)
        base_preds.append(b)
        base_metas.append(bm)
        l, lm = ask_scene(it, args.local_scene, args.timeout)
        local_preds.append(l)
        local_metas.append(lm)
        print(
            f"  [{i}/{len(items)}] {it['id']} gold={it['expected']} "
            f"base={b}({bm['latency_ms']}ms) local={l}({lm['latency_ms']}ms)",
            flush=True,
        )

    base_res = summarize(items, base_preds, base_metas, f"base(api:{args.base_scene})")
    local_res = summarize(items, local_preds, local_metas, f"local(v6:{args.local_scene})")
    base_res["confusion"] = {
        g: dict(Counter(p for it, p in zip(items, base_preds) if it["expected"] == g))
        for g in VERDICTS
    }
    local_res["confusion"] = {
        g: dict(Counter(p for it, p in zip(items, local_preds) if it["expected"] == g))
        for g in VERDICTS
    }

    for res in (base_res, local_res):
        print(
            f"\n[{res['tag']}] 严格 {res['agreement']}（{res['correct']}/{res['total']}）"
            f" / invalid {res['invalid']} / stub {res['stub']} / fallback {res['fallback']}"
            f" / 平均 {res['latency_ms']['avg']}ms（p50 {res['latency_ms']['p50']}ms）"
        )
        for cat, v in res["per_category"].items():
            print(f"   - {cat}: {v['agreement']}（{v['correct']}/{v['total']}）")

    try:
        with httpx.Client(timeout=60) as c:
            for res, preds in ((base_res, base_preds), (local_res, local_preds)):
                records = [
                    {"expected_verdict": it["expected"], "actual_verdict": p or "invalid"}
                    for it, p in zip(items, preds)
                ]
                m = c.post(f"{EVAL}/eval/judge/run", json={"records": records}, headers=EVAL_HEADERS).json()["data"]["metrics"]
                print(f"[eval-platform] {res['tag']} 一致率 {m['agreement_rate']}（{m['agreed']}/{m['total']}）")
    except Exception as exc:  # noqa: BLE001
        print(f"评测中台提交失败（不影响本地报告）：{exc}")

    out_dir = ROOT / "docs" / "eval"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"ab_gateway_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(
        json.dumps(
            {
                "eval_file": args.eval_file,
                "base_scene": args.base_scene,
                "local_scene": args.local_scene,
                "results": [base_res, local_res],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\n报告已保存：{out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
