"""评测集标注与评测执行脚本。

构建一份含 20 条标准答案（gold）要求的招标评测 PDF：
  1. 通过 bid-app 走完整链路（上传→解析→LLM抽取→资料匹配→LLM符合性自查）
  2. 将 gold 标注与系统输出提交 eval-platform，产出抽取 P/R/F1 与判定一致率
  3. 打印评测报告

用法（bid-app、eval-platform、model-gateway 均需运行）：
    python scripts/build_evalset.py
"""
import io
import os
import sys
from pathlib import Path

import httpx

BID = "http://127.0.0.1:8001"
EVAL = "http://127.0.0.1:8003"
EVAL_HEADERS = {"X-API-Key": os.environ["EVAL_API_KEY"]} if os.environ.get("EVAL_API_KEY") else {}

# ---------- 标准答案（gold） ----------
# 字段：content=PDF中原文行, nature, category, judge_type, judge_value, expected=期望判定
GOLD = [
    # 第一章 资格审查
    {"content": "★投标人须具备建筑装修装饰工程专业承包一级资质", "nature": "star", "category": "qualification", "judge_type": "document", "judge_value": "", "expected": "pass"},
    {"content": "投标人须具有独立法人资格，持有效营业执照", "nature": "normal", "category": "qualification", "judge_type": "document", "judge_value": "", "expected": "partial"},
    # 注意：企业资料库实际含"安全生产许可证"（无有效期字段）→ 按判定纪律3应为 partial
    {"content": "投标人须具备有效的安全生产许可证", "nature": "normal", "category": "qualification", "judge_type": "document", "judge_value": "", "expected": "partial"},
    {"content": "项目负责人须具备建筑工程专业一级注册建造师证书", "nature": "normal", "category": "qualification", "judge_type": "document", "judge_value": "", "expected": "insufficient"},
    # 第二章 业绩要求
    {"content": "近三年承接过类似装修工程业绩不少于3个", "nature": "normal", "category": "performance", "judge_type": "numeric", "judge_value": "3", "expected": "pass"},
    {"content": "★须提供单项合同金额500万元以上的类似业绩不少于1个", "nature": "star", "category": "performance", "judge_type": "numeric", "judge_value": "1", "expected": "pass"},
    {"content": "以上业绩须提供合同复印件及验收证明", "nature": "normal", "category": "performance", "judge_type": "document", "judge_value": "", "expected": "pass"},
    # 第三章 财务要求
    {"content": "投标人须提供经审计的2024年度财务报告", "nature": "normal", "category": "finance", "judge_type": "document", "judge_value": "", "expected": "insufficient"},
    {"content": "投标保证金不得超过项目估算价的2%", "nature": "normal", "category": "finance", "judge_type": "numeric", "judge_value": "2", "expected": "insufficient"},
    # 第四章 技术要求
    {"content": "装修材料须达到E1级环保标准", "nature": "normal", "category": "tech", "judge_type": "document", "judge_value": "", "expected": "insufficient"},
    {"content": "施工工期不得超过120日历天", "nature": "normal", "category": "tech", "judge_type": "numeric", "judge_value": "120", "expected": "insufficient"},
    {"content": "本项目为实质性要求，不满足将导致废标", "nature": "star_inferred", "category": "tech", "judge_type": "document", "judge_value": "", "expected": "insufficient"},
    # 第五章 评分办法
    {"content": "类似业绩每个得2分，最多10分", "nature": "normal", "category": "score", "judge_type": "document", "judge_value": "", "expected": "pass"},
    {"content": "具备一级资质证书得5分", "nature": "normal", "category": "score", "judge_type": "document", "judge_value": "", "expected": "pass"},
    {"content": "施工组织方案科学合理得0-10分", "nature": "normal", "category": "score", "judge_type": "document", "judge_value": "", "expected": "insufficient"},
    # 第六章 形式要求
    {"content": "投标文件正本一份副本四份，密封递交", "nature": "normal", "category": "formal", "judge_type": "document", "judge_value": "", "expected": "insufficient"},
    {"content": "投标函须加盖投标人公章并由法定代表人签字", "nature": "normal", "category": "formal", "judge_type": "document", "judge_value": "", "expected": "insufficient"},
    {"content": "投标文件递交截止时间为2025年1月20日9时30分", "nature": "normal", "category": "formal", "judge_type": "document", "judge_value": "", "expected": "insufficient"},
]

CHAPTERS = [
    "第一章 资格审查要求",
    "第二章 业绩要求",
    "第三章 财务要求",
    "第四章 技术要求",
    "第五章 评分办法",
    "第六章 形式要求",
]


def make_eval_pdf() -> bytes:
    import pymupdf as fitz

    lines: list[str] = ["某市文化中心装修改造工程施工招标文件（评测样本）", "投标人须知前附表"]
    idx = 0
    for ch in CHAPTERS:
        lines.append(ch)
        for _ in range(5):
            if idx < len(GOLD):
                lines.append(GOLD[idx]["content"])
                idx += 1
    doc = fitz.open()
    page = doc.new_page()
    page.insert_textbox(fitz.Rect(40, 40, 555, 800), "\n".join(lines), fontname="china-s", fontsize=11)
    buf = io.BytesIO()
    doc.save(buf)
    doc.close()
    return buf.getvalue()


def main() -> int:
    # 1) bid-app：登录 → 建项目 → 上传解析抽取
    c = httpx.Client(timeout=300)
    tok = c.post(f"{BID}/api/auth/login", json={"username": "admin", "password": "admin123"}).json()["data"]["access_token"]
    h = {"Authorization": "Bearer " + tok}

    pid = c.post(f"{BID}/api/projects", headers=h, json={"name": "评测集标注项目"}).json()["data"]["id"]
    pdf = make_eval_pdf()
    fid = c.post(f"{BID}/api/projects/{pid}/files", headers=h, files={"file": ("eval_tender.pdf", pdf, "application/pdf")}).json()["data"]["id"]
    c.post(f"{BID}/api/files/{fid}/parse", headers=h)
    ext = c.post(f"{BID}/api/files/{fid}/extract", headers=h).json()["data"]
    print(f"[extract] mode={ext['mode']} count={ext['count']}（gold={len(GOLD)}）")
    preds = c.get(f"{BID}/api/projects/{pid}/requirements", headers=h).json()["data"]["items"]

    # 2) gold ↔ 预测对齐（gold 内容 ⊆ 预测内容 视为命中）
    aligned: list[dict] = []
    matched_flags: list[bool] = []
    matched_pred_contents: set[str] = set()
    for i, g in enumerate(GOLD, 1):
        hit = next((p for p in preds if g["content"] in p["content"] or p["content"] in g["content"]), None)
        matched_flags.append(hit is not None)
        if hit:
            matched_pred_contents.add(hit["content"])
            aligned.append({
                "item_no": i,
                "content": g["content"],
                "clause_nature": hit["clause_nature"],
                "category": hit["category"],
            })
    print(f"[align] gold命中 {sum(matched_flags)}/{len(GOLD)}；未命中：")
    for g, ok in zip(GOLD, matched_flags):
        if not ok:
            print("   MISS:", g["content"][:40])

    # 未命中 gold 的预测也要送评，否则 precision 结构性恒为 1
    predicted_payload = list(aligned)
    next_no = len(GOLD) + 1
    for p in preds:
        if p["content"] in matched_pred_contents:
            continue
        predicted_payload.append(
            {
                "item_no": next_no,
                "content": p["content"],
                "clause_nature": p.get("clause_nature", ""),
                "category": p.get("category", ""),
            }
        )
        next_no += 1
    print(f"[align] 预测总数 {len(predicted_payload)}（其中 {len(predicted_payload) - len(aligned)} 条未命中 gold）")

    # 3) 注册企业资料（构造可判定 gold 判定值的资料面）
    for cert in ("营业执照", "建筑业企业资质证书（一级）"):
        c.post(f"{BID}/api/company/certs", headers=h, json={"cert_name": cert, "cert_level": "一级"})
    for name in ("市一中实验楼装修工程", "市图书馆改造装修工程", "市体育馆装修工程", "市医院门诊楼装修工程"):
        c.post(
            f"{BID}/api/company/performances",
            headers=h,
            json={"project_name": name, "contract_amount": "800万元", "sign_date": "2024-06-15", "acceptance": True},
        )

    # 4) LLM 符合性自查 → 收集实际判定
    c.post(f"{BID}/api/projects/{pid}/check/run", headers=h)
    report = c.get(f"{BID}/api/projects/{pid}/check/report", headers=h).json()["data"]["items"]
    judge_records = []
    for g, ok in zip(GOLD, matched_flags):
        if not ok:
            continue
        actual = next((r for r in report if g["content"] in (r.get("tender_quote") or "") or (r.get("tender_quote") or "") in g["content"]), None)
        if actual:
            judge_records.append({"expected_verdict": g["expected"], "actual_verdict": actual["verdict"]})

    # 5) 提交评测中台
    ds = c.post(f"{EVAL}/datasets", json={"name": "招标要求抽取评测集-v2", "metric_type": "extract", "items": [
        {"item_no": i, "content": g["content"], "clause_nature": g["nature"], "category": g["category"]}
        for i, g in enumerate(GOLD, 1)
    ]}, headers=EVAL_HEADERS).json()["data"]
    ex = c.post(f"{EVAL}/eval/extract/run", json={"dataset_id": ds["id"], "predicted": predicted_payload}, headers=EVAL_HEADERS).json()["data"]["metrics"]
    jd = c.post(f"{EVAL}/eval/judge/run", json={"records": judge_records}, headers=EVAL_HEADERS).json()["data"]["metrics"]

    print("\n========== 评测报告 ==========")
    print(f"[抽取评测] P={ex['precision']} R={ex['recall']} F1={ex['f1']} 条款性质准确率={ex['clause_nature_accuracy']}")
    print(f"           命中 {ex['matched']}/{ex['total_expected']}，预测总数 {ex['total_predicted']}")
    print(f"[判定评测] 一致率 {jd['agreement_rate']}（{jd['agreed']}/{jd['total']}）")
    print(f"\n项目ID={pid}（可在前端查看抽取与自查详情）；数据集ID={ds['id']}（eval-platform /datasets）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
