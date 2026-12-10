"""v4 SFT 数据生成：基于 202 条要求池生成约 2,400 条，判定为主、负样本均衡。

组成（默认）：
  判定解释 1,700（pass/partial/insufficient 均衡 + fail 难例）
  应答生成   480（8 套模板 + 证据变体）
  条款分类   240（两种提问方式）
隔离：要求池与评测 gold、v4 评测集均零重叠（脚本断言）。

用法：python training/build_v4_data.py
输出：training/data/sft_v4_train.jsonl / sft_v4_val.jsonl
"""
import json
import random
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "bid-app" / "scripts"))

from build_evalset import GOLD  # noqa: E402
from v4_requirements import CATS, build_eval_reqs, build_train_reqs  # noqa: E402

random.seed(20261211)
OUT_DIR = HERE / "data"

BASE_MATERIALS = ["营业执照（有效期内）", "开户许可证", "法定代表人身份证明"]
DISTRACTORS = ["办公场所租赁合同", "社保缴纳证明", "近三年纳税信用等级证明", "员工花名册",
               "质量管理手册", "信息安全管理手册", "售后服务网点清单", "知识产权证书清单"]
PREFIXES = ["企业资料：", "已提交材料：", "资料清单：", "现有资料："]

JUDGE_SYSTEM = (
    "你是招投标符合性审查专家。依据给定资料判定要求是否满足，verdict 只能取 pass/partial/fail/insufficient，"
    "禁止臆测资料。只输出 JSON: {\"verdict\": \"...\", \"reason\": \"80字内\"}"
)
RESPONSE_SYSTEM = "你是投标文件撰写专家。根据招标要求撰写规范应答，风格：客观、简练、逐条响应、注明证明材料索引。"
CLASSIFY_SYSTEM = (
    "你是招投标文件分析专家。对条款输出JSON分类："
    "{\"category\": \"qualification|performance|finance|tech|score|formal\", "
    "\"clause_nature\": \"star|star_inferred|normal\", "
    "\"judge_type\": \"boolean|numeric|document\", \"judge_value\": \"数值或空\"}。只输出JSON。"
)
RESPONSE_TEMPLATES = [
    "响应：完全满足。我司具备{ev}，满足本{cat}全部要求，证明材料详见附件{sec}.{page}。",
    "响应：满足。针对本条{cat}要求，我司{ev}，相关证明见投标文件第{page}页。",
    "响应：完全响应。我司{ev}，符合招标文件关于{cat}的规定，证明材料索引：附件{sec}-{page}。",
    "响应：满足要求。我方{ev}，并承诺严格按招标文件执行，证明材料见{sec}.{page}。",
    "响应：无偏离。我司{ev}，可提供原件备查，详见附件{sec}.{page}。",
    "响应：完全满足，无偏离。我司{ev}，证明材料附于第{page}页。",
    "响应：满足。{ev}，现随投标文件提交，索引附件{sec}.{page}。",
    "响应：我方完全响应本{cat}要求，{ev}，详见证明材料{sec}.{page}。",
]
CAT_NAME = {"qualification": "资格要求", "performance": "业绩要求", "finance": "财务要求",
            "tech": "技术要求", "score": "评分项", "formal": "形式要求"}


def _materials(evidence: str, n_distract: int) -> str:
    items = [evidence] + BASE_MATERIALS + random.sample(DISTRACTORS, n_distract)
    random.shuffle(items)
    return random.choice(PREFIXES) + "；".join(items)


def _judge_sample(req: dict, verdict: str, tpl_idx: int) -> list[dict]:
    if verdict == "pass":
        ev = req["pass_ev"]
        mats = _materials(ev, 2)
        reason = f"资料中已提供{ev[:36]}等有效材料，满足要求。"
    elif verdict == "partial":
        ev = req["partial_ev"]
        mats = _materials(ev, 2)
        reason = f"资料显示{ev[:36]}，关键信息不完整，需补充后确认。"
    elif verdict == "fail":
        ev = req["fail_ev"]
        mats = _materials(ev, 2)
        reason = f"资料显示{ev[:36]}，明确不满足要求。"
    else:
        mats = random.choice(PREFIXES) + "；".join(BASE_MATERIALS + random.sample(DISTRACTORS, 4))
        reason = f"资料中未见{req['key']}，无法判定，需补充。"
    prompts = [
        f"投标要求：{req['content']}\n{mats}",
        f"要求：{req['content']}\n可用资料：{mats}\n请给出判定。",
        f"请判定以下要求是否满足：\n要求：{req['content']}\n{mats}",
        f"依据现有资料审核该条款：\n条款：{req['content']}\n{mats}",
    ]
    return [
        {"role": "system", "content": JUDGE_SYSTEM},
        {"role": "user", "content": prompts[tpl_idx % len(prompts)]},
        {"role": "assistant", "content": json.dumps({"verdict": verdict, "reason": reason}, ensure_ascii=False)},
    ]


def _response_sample(req: dict) -> list[dict]:
    out = random.choice(RESPONSE_TEMPLATES).format(
        ev=req["pass_ev"], cat=CAT_NAME[req["category"]],
        sec=random.randint(2, 9), page=random.randint(3, 60),
    )
    return [
        {"role": "system", "content": RESPONSE_SYSTEM},
        {"role": "user", "content": f"招标要求：{req['content']}"},
        {"role": "assistant", "content": out},
    ]


def _classify_sample(req: dict, variant: int) -> list[dict]:
    answer = {"category": req["category"], "clause_nature": req["nature"],
              "judge_type": req["judge_type"], "judge_value": req["judge_value"]}
    user = req["content"] if variant == 0 else f"请对以下条款做结构化分类：\n{req['content']}"
    return [
        {"role": "system", "content": CLASSIFY_SYSTEM},
        {"role": "user", "content": user},
        {"role": "assistant", "content": json.dumps(answer, ensure_ascii=False)},
    ]


def _assert_isolation(train_reqs: list[dict]) -> None:
    gold = {g["content"] for g in GOLD}
    eval_reqs = {r["content"] for r in build_eval_reqs()}
    train = {r["content"] for r in train_reqs}
    assert not (train & gold), f"训练集与旧评测 gold 重叠：{list(train & gold)[:3]}"
    assert not (train & eval_reqs), f"训练集与 v4 评测集重叠：{list(train & eval_reqs)[:3]}"
    assert not (eval_reqs & gold), f"v4 评测集与旧 gold 重叠：{list(eval_reqs & gold)[:3]}"
    assert len(train_reqs) >= 200, f"要求池不足 200：{len(train_reqs)}"


def build_samples() -> tuple[list[list[dict]], dict]:
    reqs = build_train_reqs()
    _assert_isolation(reqs)
    samples: list[list[dict]] = []
    fail_reqs = [r for r in reqs if r["fail_ev"]]

    # 判定：每要求 pass/partial/insufficient 各 2 = 1,212
    for i, req in enumerate(reqs):
        for k in range(2):
            samples.append(_judge_sample(req, "pass", i + k))
            samples.append(_judge_sample(req, "insufficient", i + k + 1))
            samples.append(_judge_sample(req, "partial", i + k + 2))
    # fail 难例：每个可失败要求 2 条
    for req in fail_reqs:
        samples.append(_judge_sample(req, "fail", 0))
        samples.append(_judge_sample(req, "fail", 3))
    # 补足 1,700：追加 insufficient（最需要强化的边界）
    need = 1700 - len(samples)
    for i in range(max(0, need)):
        req = reqs[i % len(reqs)]
        samples.append(_judge_sample(req, "insufficient", i))

    # 应答 480：202×2=404，再随机补 76
    resp = [_response_sample(r) for r in reqs for _ in range(2)]
    while len(resp) < 480:
        resp.append(_response_sample(random.choice(reqs)))
    samples.extend(resp[:480])

    # 分类 240：202×1 + 38 条变体
    cls = [_classify_sample(r, 0) for r in reqs]
    while len(cls) < 240:
        cls.append(_classify_sample(random.choice(reqs), 1))
    samples.extend(cls[:240])

    random.shuffle(samples)
    stats = {
        "total": len(samples),
        "tasks": dict(Counter(_task_of(s) for s in samples)),
        "verdicts": dict(Counter(
            json.loads(s[-1]["content"]).get("verdict")
            for s in samples if _task_of(s) == "判定解释"
        )),
        "requirements": len(reqs),
    }
    return samples, stats


def _task_of(sample: list[dict]) -> str:
    sys_text = sample[0]["content"]
    if "符合性审查专家" in sys_text:
        return "判定解释"
    if "撰写专家" in sys_text:
        return "应答生成"
    return "条款分类"


def main() -> None:
    samples, stats = build_samples()
    n_val = len(samples) // 10
    val, train = samples[:n_val], samples[n_val:]
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for name, data in (("sft_v4_train.jsonl", train), ("sft_v4_val.jsonl", val)):
        with open(OUT_DIR / name, "w", encoding="utf-8") as f:
            for s in data:
                f.write(json.dumps({"messages": s}, ensure_ascii=False) + "\n")
        print(f"{name}: {len(data)} 条")
    print(f"总计 {stats['total']} 条；要求池 {stats['requirements']} 条")
    print("任务分布:", stats["tasks"])
    print("判定 verdict 分布:", stats["verdicts"])
    print("隔离校验: 通过（训练池 / v4 评测集 / 旧 gold 三方零重叠）")


if __name__ == "__main__":
    main()
