"""SFT 训练集生成（v3）：500 条，判定任务为主，负样本均衡，与评测集零重叠。

设计要点（针对 v2 的 pass 偏置）：
  1. 判定样本 300 条（占 59.9%），四类 verdict 都有覆盖，insufficient 明显加权；
  2. 每条 insufficient 只给"相似但不足"的干扰材料，强制模型学会"资料缺失→不足"；
  3. 应答生成 121 条（8 套模板 + 证据变体），分类 80 条，避免单一模板风格覆盖；
  4. 要求池 40 条与评测 gold（18 条）完全隔离，脚本内置泄漏断言。

输出：training/data/sft_train.jsonl / sft_val.jsonl（9:1，messages 格式）
用法：python training/build_sft_dataset.py
"""
import json
import random
import sys
from collections import Counter
from pathlib import Path

random.seed(20261209)

OUT_DIR = Path(__file__).parent / "data"
ROOT = Path(__file__).parent.parent

# ---------- 与评测集隔离校验 ----------
sys.path.insert(0, str(ROOT / "bid-app" / "scripts"))
from build_evalset import GOLD  # noqa: E402

GOLD_TEXTS = [g["content"] for g in GOLD]

# ---------- 要求池（40 条，全部不在评测集内） ----------
# pass_ev=满足证据；partial_ev=材料存在但关键信息缺失；fail_ev=明确不满足（可空）；key=缺失材料名
REQ_POOL: list[dict] = [
    # 资格
    {"content": "★投标人须具备电子与智能化工程专业承包二级及以上资质", "category": "qualification", "nature": "star", "judge_type": "document", "judge_value": "",
     "pass_ev": "电子与智能化工程专业承包二级资质证书（证书编号D2345，有效期至2028-06-30）",
     "partial_ev": "电子与智能化工程专业承包二级资质证书（未载明有效期）",
     "fail_ev": "电子与智能化工程专业承包三级资质证书（等级不足）", "key": "电子与智能化工程专业承包二级资质证书"},
    {"content": "投标人须持有有效的ISO9001质量管理体系认证证书", "category": "qualification", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "ISO9001质量管理体系认证证书（证书编号00123，有效期至2027-05-31）",
     "partial_ev": "ISO9001质量管理体系认证证书（未载明有效期）",
     "fail_ev": "ISO9001质量管理体系认证证书（已过期，有效期至2024-12-31）", "key": "ISO9001认证证书"},
    {"content": "投标人须具备信息系统安全等级保护备案证明（三级）", "category": "qualification", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "信息系统安全等级保护三级备案证明（备案号33010012345）",
     "partial_ev": "信息系统安全等级保护备案证明（未载明等级）", "fail_ev": "", "key": "等保三级备案证明"},
    {"content": "项目技术负责人须具备高级工程师职称", "category": "qualification", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "项目技术负责人张工，高级工程师职称证书（编号G2020123）",
     "partial_ev": "项目技术负责人张工，工程师职称证书（中级）",
     "fail_ev": "项目技术负责人仅有助理工程师职称", "key": "高级工程师职称证书"},
    {"content": "投标人须为增值税一般纳税人", "category": "qualification", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "增值税一般纳税人资格登记表（认定日期2020-03-01）",
     "partial_ev": "增值税一般纳税人资格登记表（未载明认定日期）", "fail_ev": "", "key": "增值税一般纳税人证明"},
    {"content": "★投标人须具备建筑机电安装工程专业承包三级及以上资质", "category": "qualification", "nature": "star", "judge_type": "document", "judge_value": "",
     "pass_ev": "建筑机电安装工程专业承包三级资质证书（有效期至2027-12-31）",
     "partial_ev": "建筑机电安装工程专业承包三级资质证书（未载明有效期）",
     "fail_ev": "建筑机电安装工程专业承包资质证书已过期（有效期至2024-01-31）", "key": "建筑机电安装工程专业承包资质证书"},
    {"content": "★投标人须具备涉密信息系统集成资质乙级及以上", "category": "qualification", "nature": "star", "judge_type": "document", "judge_value": "",
     "pass_ev": "涉密信息系统集成资质证书（乙级，有效期至2029-03-31）",
     "partial_ev": "涉密信息系统集成资质证书（乙级，未载明有效期）",
     "fail_ev": "涉密信息系统集成资质证书（丙级）", "key": "涉密信息系统集成资质乙级证书"},
    {"content": "投标人须提供营业执照、开户许可证复印件", "category": "qualification", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "营业执照复印件、开户许可证复印件（均加盖公章）",
     "partial_ev": "仅提供营业执照复印件，缺少开户许可证", "fail_ev": "", "key": "开户许可证复印件"},
    # 业绩
    {"content": "近五年完成同类智能化项目业绩不少于2个", "category": "performance", "nature": "normal", "judge_type": "numeric", "judge_value": "2",
     "pass_ev": "业绩：市政务中心智能化改造项目（合同额680万元，2023-05签订，已验收）；市档案馆智能化项目（合同额520万元，2022-09签订，已验收）",
     "partial_ev": "业绩：市政务中心智能化改造项目1个（合同额680万元，已验收），另1个项目缺少验收证明",
     "fail_ev": "业绩：同类智能化项目仅1个（合同额300万元）", "key": "同类智能化项目业绩"},
    {"content": "★须提供单项合同金额300万元以上的数据中心项目业绩1个", "category": "performance", "nature": "star", "judge_type": "numeric", "judge_value": "1",
     "pass_ev": "业绩：市大数据中心机房建设项目（合同额860万元，2023-11签订，已验收）",
     "partial_ev": "业绩：数据中心项目合同（合同额860万元，未提供验收证明）",
     "fail_ev": "业绩：数据中心项目合同额280万元（低于300万元）", "key": "300万元以上数据中心项目业绩"},
    {"content": "近三年同类项目获得省级以上优质工程奖项不少于1项", "category": "performance", "nature": "normal", "judge_type": "numeric", "judge_value": "1",
     "pass_ev": "获奖：2023年度省优质工程奖（市政务中心智能化项目）",
     "partial_ev": "获奖：市级优质工程奖1项（非省级以上）", "fail_ev": "", "key": "省级以上优质工程奖项"},
    {"content": "投标人须提供业绩项目的验收报告扫描件", "category": "performance", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "业绩验收报告扫描件：市政务中心项目、市档案馆项目（均加盖建设单位公章）",
     "partial_ev": "业绩验收报告扫描件：仅提供市政务中心项目1份", "fail_ev": "", "key": "业绩项目验收报告"},
    {"content": "近三年完成的政务信息化项目不少于4个", "category": "performance", "nature": "normal", "judge_type": "numeric", "judge_value": "4",
     "pass_ev": "政务信息化项目4个：市政务云、市数据共享平台、市一网通办、市监管平台（均2022-2024年完成）",
     "partial_ev": "政务信息化项目3个，另1个为商业项目（非政务）",
     "fail_ev": "政务信息化项目2个", "key": "政务信息化项目业绩"},
    {"content": "近三年承担过省级政务云平台建设项目不少于1个", "category": "performance", "nature": "normal", "judge_type": "numeric", "judge_value": "1",
     "pass_ev": "业绩：省政务云平台建设项目（合同额4200万元，2023年验收）",
     "partial_ev": "业绩：市级政务云平台项目（非省级）", "fail_ev": "", "key": "省级政务云平台业绩"},
    # 财务
    {"content": "投标人近三年年均营业收入不低于2000万元", "category": "finance", "nature": "normal", "judge_type": "numeric", "judge_value": "2000",
     "pass_ev": "财务：2022-2024年营业收入分别为2100万元、2350万元、2600万元，年均2350万元",
     "partial_ev": "财务：2023年营业收入1800万元，2022/2024年数据缺失",
     "fail_ev": "财务：近三年年均营业收入1500万元", "key": "近三年营业收入数据"},
    {"content": "投标人须提供银行出具的资信证明（AAA级）", "category": "finance", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "银行资信证明（AAA级，出具日期2026-01-10）",
     "partial_ev": "银行资信证明（AA级）", "fail_ev": "", "key": "AAA级银行资信证明"},
    {"content": "投标保证金金额为人民币5万元", "category": "finance", "nature": "normal", "judge_type": "numeric", "judge_value": "5",
     "pass_ev": "投标保证金：已缴纳人民币5万元（银行回单编号B20260101）",
     "partial_ev": "投标保证金：缴纳人民币3万元（金额不足）", "fail_ev": "", "key": "投标保证金缴纳凭证"},
    {"content": "投标人近三年无连续亏损", "category": "finance", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "财务：2022-2024年均盈利（审计报告标准无保留意见）",
     "partial_ev": "财务：2023年亏损，2022/2024年盈利",
     "fail_ev": "财务：2023、2024连续两年亏损", "key": "近三年审计财务报告"},
    {"content": "须提供近六个月依法缴纳税收的证明材料", "category": "finance", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "完税证明：2025年7月-12月连续缴纳增值税及所得税",
     "partial_ev": "完税证明：仅提供2025年10-12月", "fail_ev": "", "key": "近六个月完税证明"},
    {"content": "投标人资产负债率不高于70%", "category": "finance", "nature": "normal", "judge_type": "numeric", "judge_value": "70",
     "pass_ev": "财务：2024年末资产负债率58%（审计报告）",
     "partial_ev": "财务：2024年末资产负债率68%，但审计报告未附",
     "fail_ev": "财务：2024年末资产负债率82%", "key": "资产负债率数据"},
    # 技术
    {"content": "系统须支持国产化操作系统（麒麟/统信）部署", "category": "tech", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "适配证明：系统已完成麒麟V10、统信UOS适配测试并出具报告",
     "partial_ev": "适配说明：仅完成麒麟V10适配，统信UOS未测试", "fail_ev": "", "key": "国产化操作系统适配证明"},
    {"content": "平台须支持不少于500个并发用户访问", "category": "tech", "nature": "normal", "judge_type": "numeric", "judge_value": "500",
     "pass_ev": "性能测试报告：并发用户1000时响应时间1.2秒（第三方检测）",
     "partial_ev": "性能测试报告：并发用户500时通过，1000时未测试",
     "fail_ev": "性能测试报告：最大并发用户300", "key": "并发性能测试报告"},
    {"content": "★核心设备须提供原厂授权及三年质保承诺", "category": "tech", "nature": "star", "judge_type": "document", "judge_value": "",
     "pass_ev": "核心设备原厂授权书（编号A2026001）及三年质保承诺函",
     "partial_ev": "核心设备原厂授权书，质保承诺为一年", "fail_ev": "", "key": "原厂授权及三年质保承诺"},
    {"content": "数据存储须满足等保三级加密要求", "category": "tech", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "技术方案：数据存储采用SM4加密，已通过等保三级测评",
     "partial_ev": "技术方案：数据存储采用AES加密，未说明等保三级符合性", "fail_ev": "", "key": "等保三级加密方案"},
    {"content": "系统可用性不低于99.9%", "category": "tech", "nature": "normal", "judge_type": "numeric", "judge_value": "99.9",
     "pass_ev": "运维方案：近一年系统可用性99.95%（监控报表）",
     "partial_ev": "运维方案：承诺可用性99.9%，无历史监控数据",
     "fail_ev": "运维方案：历史可用性99.5%", "key": "系统可用性监控数据"},
    {"content": "须提供完整的灾备方案（RTO≤30分钟）", "category": "tech", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "灾备方案：同城双活+异地备份，RTO 15分钟、RPO 5分钟",
     "partial_ev": "灾备方案：RTO 60分钟（不满足≤30分钟）", "fail_ev": "", "key": "灾备方案"},
    {"content": "系统须支持IPv6双栈访问", "category": "tech", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "技术方案：支持IPv6/IPv4双栈，已提供运营商IPv6开通证明",
     "partial_ev": "技术方案：支持IPv6改造，未提供开通证明", "fail_ev": "", "key": "IPv6双栈支持证明"},
    {"content": "须提供7×24小时运维服务（响应时间≤30分钟）", "category": "tech", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "运维服务承诺：7×24小时，故障响应≤15分钟",
     "partial_ev": "运维服务承诺：7×24小时，故障响应≤2小时", "fail_ev": "", "key": "7×24运维服务承诺"},
    # 评分
    {"content": "类似项目业绩每提供1个得1分，最多5分", "category": "score", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "评分响应对照：已提供5个类似项目业绩（每个1分，满分5分）",
     "partial_ev": "评分响应对照：已提供3个类似项目业绩（3分）", "fail_ev": "", "key": "类似项目业绩清单"},
    {"content": "项目经理具备PMP证书得3分", "category": "score", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "项目经理PMP证书（编号PMP2020123，有效期至2027-08）",
     "partial_ev": "项目经理PMP证书（已过期）", "fail_ev": "", "key": "PMP证书"},
    {"content": "技术方案完整性、先进性得0-15分", "category": "score", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "技术方案完整：含总体架构、数据架构、安全方案、实施方案（专家评分12-15分）",
     "partial_ev": "技术方案仅含总体架构与实施方案（专家评分6-10分）", "fail_ev": "", "key": "技术方案文本"},
    {"content": "售后服务体系完善程度得0-8分", "category": "score", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "售后服务方案：7×24小时响应、4小时到场、备件库清单（专家评分7-8分）",
     "partial_ev": "售后服务方案：仅提供5×8小时响应（专家评分3-5分）", "fail_ev": "", "key": "售后服务方案"},
    {"content": "国产化适配程度得0-6分", "category": "score", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "国产化适配清单：操作系统、数据库、中间件全适配（得6分）",
     "partial_ev": "国产化适配清单：仅操作系统适配（得2分）", "fail_ev": "", "key": "国产化适配清单"},
    # 形式
    {"content": "投标文件须胶装成册，正本一份副本三份", "category": "formal", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "投标文件：胶装成册，正本1份、副本3份（清点确认）",
     "partial_ev": "投标文件：胶装成册，正本1份、副本2份", "fail_ev": "", "key": "投标文件装订与份数"},
    {"content": "投标文件须由法定代表人或授权代表签字并加盖公章", "category": "formal", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "投标文件：法定代表人签字并加盖公章（逐页核验）",
     "partial_ev": "投标文件：加盖公章，但授权代表未签字", "fail_ev": "", "key": "签字盖章页"},
    {"content": "投标文件须包含开标一览表及分项报价表", "category": "formal", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "投标文件：含开标一览表、分项报价表（格式与招标文件一致）",
     "partial_ev": "投标文件：含开标一览表，缺少分项报价表", "fail_ev": "", "key": "开标一览表及分项报价表"},
    {"content": "电子投标文件须为PDF格式并加盖电子签章", "category": "formal", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "电子投标文件：PDF格式，已加盖CA电子签章（验签通过）",
     "partial_ev": "电子投标文件：PDF格式，未加盖电子签章", "fail_ev": "", "key": "电子签章验签记录"},
    {"content": "投标文件递交截止时间为2026年3月15日9时00分", "category": "formal", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "递交记录：2026-03-15 08:40完成递交（平台回执）",
     "partial_ev": "递交计划：拟于2026-03-15 09:20递交（晚于截止时间）", "fail_ev": "", "key": "递交时间安排"},
    {"content": "投标函须按招标文件给定格式填写，不得修改", "category": "formal", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "投标函：按给定格式填写，无删改（核对一致）",
     "partial_ev": "投标函：格式基本一致，但删除了部分条款", "fail_ev": "", "key": "投标函格式核对"},
    {"content": "投标文件须包含中小企业声明函（如适用）", "category": "formal", "nature": "normal", "judge_type": "document", "judge_value": "",
     "pass_ev": "中小企业声明函：已提供并加盖公章",
     "partial_ev": "中小企业声明函：已提供，未加盖公章", "fail_ev": "", "key": "中小企业声明函"},
]

CAT_NAME = {"qualification": "资格要求", "performance": "业绩要求", "finance": "财务要求",
            "tech": "技术要求", "score": "评分项", "formal": "形式要求"}

BASE_MATERIALS = ["营业执照（有效期内）", "开户许可证", "法定代表人身份证明"]
DISTRACTORS = ["办公场所租赁合同", "社保缴纳证明", "近三年纳税信用等级证明", "员工花名册",
               "质量管理手册", "信息安全管理手册", "售后服务网点清单"]
PREFIXES = ["企业资料：", "已提交材料：", "资料清单：", "现有资料："]

JUDGE_SYSTEM = (
    "你是招投标符合性审查专家。依据给定资料判定要求是否满足，verdict 只能取 pass/partial/fail/insufficient，"
    "禁止臆测资料。只输出 JSON: {\"verdict\": \"...\", \"reason\": \"80字内\"}"
)
RESPONSE_SYSTEM = (
    "你是投标文件撰写专家。根据招标要求撰写规范应答，风格：客观、简练、逐条响应、注明证明材料索引。"
)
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


def _materials(prefix: str, evidence: str, distractors: list[str]) -> str:
    items = [evidence] + list(BASE_MATERIALS) + distractors
    random.shuffle(items)
    return prefix + "；".join(items)


def _judge_sample(req: dict, verdict: str, user_tpl: int) -> list[dict]:
    if verdict == "pass":
        ev = req["pass_ev"]
        mats = _materials(random.choice(PREFIXES), ev, random.sample(DISTRACTORS, 1))
        reason = f"资料中已提供{ev[:36]}等有效材料，满足要求。"
    elif verdict == "partial":
        ev = req["partial_ev"]
        mats = _materials(random.choice(PREFIXES), ev, random.sample(DISTRACTORS, 1))
        reason = f"资料显示{ev[:36]}，关键信息不完整，需补充后确认。"
    elif verdict == "fail":
        ev = req["fail_ev"]
        mats = _materials(random.choice(PREFIXES), ev, random.sample(DISTRACTORS, 1))
        reason = f"资料显示{ev[:36]}，明确不满足要求。"
    else:  # insufficient：只给相似但无关的干扰材料
        mats = random.choice(PREFIXES) + "；".join(BASE_MATERIALS + random.sample(DISTRACTORS, 3))
        reason = f"资料中未见{req['key']}，无法判定，需补充。"

    prompts = [
        f"投标要求：{req['content']}\n{mats}",
        f"要求：{req['content']}\n可用资料：{mats}\n请给出判定。",
        f"请判定以下要求是否满足：\n要求：{req['content']}\n{mats}",
    ]
    return [
        {"role": "system", "content": JUDGE_SYSTEM},
        {"role": "user", "content": prompts[user_tpl]},
        {"role": "assistant", "content": json.dumps({"verdict": verdict, "reason": reason}, ensure_ascii=False)},
    ]


def _response_sample(req: dict) -> list[dict]:
    out = random.choice(RESPONSE_TEMPLATES).format(
        ev=req["pass_ev"], cat=CAT_NAME[req["category"]], sec=random.randint(2, 9), page=random.randint(3, 45)
    )
    return [
        {"role": "system", "content": RESPONSE_SYSTEM},
        {"role": "user", "content": f"招标要求：{req['content']}"},
        {"role": "assistant", "content": out},
    ]


def _classify_sample(req: dict, variant: int) -> list[dict]:
    answer = {
        "category": req["category"],
        "clause_nature": req["nature"],
        "judge_type": req["judge_type"],
        "judge_value": req["judge_value"],
    }
    user = req["content"] if variant == 0 else f"请对以下条款做结构化分类：\n{req['content']}"
    return [
        {"role": "system", "content": CLASSIFY_SYSTEM},
        {"role": "user", "content": user},
        {"role": "assistant", "content": json.dumps(answer, ensure_ascii=False)},
    ]


def _assert_no_leak() -> None:
    for req in REQ_POOL:
        c = req["content"]
        for g in GOLD_TEXTS:
            assert c != g, f"训练要求与评测 gold 完全重复：{c}"
            assert c not in g and g not in c, f"训练要求与评测 gold 存在包含关系：{c} / {g}"


def build_samples() -> list[list[dict]]:
    _assert_no_leak()
    samples: list[list[dict]] = []
    fail_reqs = [r for r in REQ_POOL if r["fail_ev"]]
    no_fail_reqs = [r for r in REQ_POOL if not r["fail_ev"]]

    # 判定：pass 2 + insufficient 2 + partial 2 = 240；fail 2×13=26；额外 insufficient 27 + fail 7 → 300
    for i, req in enumerate(REQ_POOL):
        for k in range(2):
            samples.append(_judge_sample(req, "pass", user_tpl=k % 3))
            samples.append(_judge_sample(req, "insufficient", user_tpl=(k + 1) % 3))
            samples.append(_judge_sample(req, "partial", user_tpl=(k + 2) % 3))
    for req in fail_reqs:
        samples.append(_judge_sample(req, "fail", user_tpl=0))
        samples.append(_judge_sample(req, "fail", user_tpl=2))
    for req in REQ_POOL[: len(no_fail_reqs)]:
        samples.append(_judge_sample(req, "insufficient", user_tpl=1))
    for req in fail_reqs[len(fail_reqs) // 2:]:
        samples.append(_judge_sample(req, "fail", user_tpl=1))

    # 应答生成：40×3=120，再补 1 条 → 121
    for req in REQ_POOL:
        for _ in range(3):
            samples.append(_response_sample(req))
    samples.append(_response_sample(REQ_POOL[0]))

    # 条款分类：40×2=80
    for req in REQ_POOL:
        for v in range(2):
            samples.append(_classify_sample(req, v))

    random.shuffle(samples)
    return samples


def _task_of(sample: list[dict]) -> str:
    sys_text = sample[0]["content"]
    if "符合性审查专家" in sys_text:
        return "判定解释"
    if "撰写专家" in sys_text:
        return "应答生成"
    return "条款分类"


def main() -> None:
    samples = build_samples()
    n_val = max(1, len(samples) // 10)
    val, train = samples[:n_val], samples[n_val:]
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for name, data in (("sft_train.jsonl", train), ("sft_val.jsonl", val)):
        with open(OUT_DIR / name, "w", encoding="utf-8") as f:
            for s in data:
                f.write(json.dumps({"messages": s}, ensure_ascii=False) + "\n")
        print(f"{name}: {len(data)} 条")

    print(f"总计: {len(samples)} 条")
    print("任务分布:", dict(Counter(_task_of(s) for s in samples)))
    verdicts = Counter(
        json.loads(s[-1]["content"]).get("verdict")
        for s in samples
        if _task_of(s) == "判定解释"
    )
    print("判定 verdict 分布:", dict(verdicts))
    print(f"评测集隔离校验: 通过（训练要求池 {len(REQ_POOL)} 条 vs gold {len(GOLD_TEXTS)} 条，零重叠）")


if __name__ == "__main__":
    main()
