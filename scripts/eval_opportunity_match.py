"""商机匹配 F1 评测（PRD F18：商机推荐命中率，人工标注"值得投"名单 Top-K P/R/F1）。

用法：
    python scripts/eval_opportunity_match.py --labels labels.json [--base-url http://127.0.0.1:8001]

labels.json 格式（人工标注：值得投=true）：
    [{"title": "某办公楼装修项目招标公告", "worth_bidding": true}, ...]

流程：登录 bid-app → 触发商机匹配（POST /api/announcements/match）→ 按 match_score 排序
取 Top-K（K = 正例数）→ 与标注对比 → 输出 Precision / Recall / F1，并落盘 JSON 报告。
"""
import argparse
import json
import sys
import time
from pathlib import Path

import httpx

BASE_DIR = Path(__file__).resolve().parent.parent
OUT_DIR = BASE_DIR / "docs" / "eval"


def login(client: httpx.Client, base_url: str) -> dict:
    resp = client.post(f"{base_url}/api/auth/login", json={"username": "admin", "password": "admin123"})
    resp.raise_for_status()
    return {"Authorization": f"Bearer {resp.json()['data']['access_token']}"}


def fetch_scores(client: httpx.Client, base_url: str, headers: dict) -> dict[str, int]:
    """触发全量商机匹配并返回 {title: match_score}。"""
    resp = client.post(f"{base_url}/api/announcements/match", headers=headers, timeout=300.0)
    resp.raise_for_status()
    items = resp.json()["data"]["items"]
    return {i["title"]: i["match_score"] for i in items}


def evaluate(scores: dict[str, int], labels: list[dict]) -> dict:
    labeled = {l["title"]: bool(l["worth_bidding"]) for l in labels if l["title"] in scores}
    positives = [t for t, w in labeled.items() if w]
    k = max(len(positives), 1)
    ranked = sorted(labeled, key=lambda t: -scores[t])[:k]
    hit = sum(1 for t in ranked if labeled[t])
    precision = hit / len(ranked) if ranked else 0.0
    recall = hit / len(positives) if positives else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    return {
        "labeled_total": len(labeled),
        "positives": len(positives),
        "top_k": k,
        "hits_in_topk": hit,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "ranking": [{"title": t, "score": scores[t], "worth_bidding": labeled[t]} for t in sorted(labeled, key=lambda x: -scores[x])],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="商机匹配 F1 评测")
    parser.add_argument("--labels", default=str(BASE_DIR / "data" / "eval" / "opportunity_labels.json"))
    parser.add_argument("--base-url", default="http://127.0.0.1:8001")
    args = parser.parse_args()

    labels_path = Path(args.labels)
    if not labels_path.exists():
        print(f"标注文件不存在：{labels_path}")
        print('格式：[{"title": "...", "worth_bidding": true}, ...]')
        return 1
    labels = json.loads(labels_path.read_text("utf-8"))

    with httpx.Client() as client:
        headers = login(client, args.base_url)
        t0 = time.perf_counter()
        scores = fetch_scores(client, args.base_url, headers)
        elapsed = round(time.perf_counter() - t0, 1)
    missing = [l["title"] for l in labels if l["title"] not in scores]
    if missing:
        print(f"警告：{len(missing)} 条标注公告不在库中（先导入公告再评测）：{missing[:3]}")

    report = {"evaluated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "match_latency_s": elapsed, **evaluate(scores, labels)}
    print(json.dumps({k: v for k, v in report.items() if k != "ranking"}, ensure_ascii=False, indent=2))

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / f"opportunity_match_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
    print(f"报告已保存：{out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
