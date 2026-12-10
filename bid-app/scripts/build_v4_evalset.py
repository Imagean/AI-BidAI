"""v4 判定评测集生成：120 条，6 类别 × 4 verdict 分层，与训练池零重叠。

每条样本自带独立资料面（pass/partial/fail/insufficient 分别构造证据），
用于检验模型"看材料判定"的泛化能力，而不是记忆某一份固定企业资料。

用法：python bid-app/scripts/build_v4_evalset.py
输出：data/eval/v4_judge_eval.jsonl
"""
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / "training"))

from v4_requirements import build_eval_reqs, build_train_reqs  # noqa: E402

OUT = ROOT / "data" / "eval" / "v4_judge_eval.jsonl"

BASE_MATERIALS = ["营业执照（有效期内）", "开户许可证", "法定代表人身份证明"]
DISTRACTORS = ["办公场所租赁合同", "社保缴纳证明", "近三年纳税信用等级证明", "员工花名册",
               "质量管理手册", "信息安全管理手册", "售后服务网点清单", "知识产权证书清单",
               "近三年审计报告", "项目管理流程文件"]
PREFIXES = ["投标资料：", "核查材料：", "现有材料："]


def _materials(req: dict) -> str:
    verdict = req["expected"]
    if verdict == "pass":
        items = [req["pass_ev"]]
    elif verdict == "partial":
        items = [req["partial_ev"]]
    elif verdict == "fail":
        items = [req["fail_ev"]]
    else:
        items = []
    extras = BASE_MATERIALS + DISTRACTORS[:4] if verdict == "insufficient" else BASE_MATERIALS + DISTRACTORS[:2]
    merged = items + extras
    return PREFIXES[len(req["content"]) % len(PREFIXES)] + "；".join(merged)


def main() -> None:
    reqs = build_eval_reqs()
    assert len(reqs) == 120, f"评测集应为 120 条，实际 {len(reqs)}"

    train = {r["content"] for r in build_train_reqs()}
    items = []
    for i, r in enumerate(reqs, 1):
        assert r["content"] not in train, f"评测与训练要求重叠：{r['content']}"
        items.append({
            "id": f"E{i:03d}",
            "category": r["category"],
            "content": r["content"],
            "materials": _materials(r),
            "expected": r["expected"],
            "key": r["key"],
        })

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False) + "\n")

    print(f"已生成 {len(items)} 条 → {OUT}")
    print("类别分布:", dict(Counter(i["category"] for i in items)))
    print("verdict 分布:", dict(Counter(i["expected"] for i in items)))


if __name__ == "__main__":
    main()
