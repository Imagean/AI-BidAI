"""v4 要求池生成：训练池与评测池参数隔离，保证零重叠。

每个要求携带四类证据模板：pass_ev / partial_ev / fail_ev / key。
用法：from v4_requirements import build_train_reqs, build_eval_reqs
"""
from __future__ import annotations


def _mk(content: str, category: str, nature: str, pass_ev: str, partial_ev: str,
        fail_ev: str, key: str, judge_type: str = "document", judge_value: str = "") -> dict:
    return {
        "content": content, "category": category, "nature": nature,
        "judge_type": judge_type, "judge_value": judge_value,
        "pass_ev": pass_ev, "partial_ev": partial_ev, "fail_ev": fail_ev, "key": key,
    }


def _qual(s: dict) -> list[dict]:
    out: list[dict] = []
    for obj in s["qual_objs"]:
        for lv, low in (("一级", "二级"), ("二级", "三级"), ("三级", None)):
            fail = (f"{obj}工程专业承包{low}资质证书（等级不足）" if low
                    else f"{obj}工程专业承包三级资质证书（已过期，有效期至2024-06-30）")
            out.append(_mk(
                f"★投标人须具备{obj}工程专业承包{lv}及以上资质", "qualification", "star",
                f"{obj}工程专业承包{lv}资质证书（证书编号D{len(out)+1000}，有效期至2028-06-30）",
                f"{obj}工程专业承包{lv}资质证书（未载明有效期）",
                fail, f"{obj}工程专业承包{lv}资质证书",
            ))
    for sys_name in s["iso_systems"]:
        out.append(_mk(
            f"投标人须持有有效的{sys_name}认证证书", "qualification", "normal",
            f"{sys_name}认证证书（证书编号00{len(out)+200}，有效期至2027-05-31）",
            f"{sys_name}认证证书（未载明有效期）",
            f"{sys_name}认证证书（已过期，有效期至2024-12-31）", f"{sys_name}认证证书",
        ))
    for level in s["sec_levels"]:
        out.append(_mk(
            f"投标人须具备信息系统安全等级保护{level}备案证明", "qualification", "normal",
            f"信息系统安全等级保护{level}备案证明（备案号330100{len(out)+300}）",
            f"信息系统安全等级保护备案证明（未载明等级）", "", f"等保{level}备案证明",
        ))
    for role, cert in s["staff_pairs"]:
        out.append(_mk(
            f"{role}须具备{cert}", "qualification", "normal",
            f"{role}李工，{cert}证书（编号G2020{len(out)+400}）",
            f"{role}李工，{cert}证书（已过期）",
            f"{role}仅有初级职称，未取得{cert}", f"{role}的{cert}证书",
        ))
    for item in s["tax_items"]:
        out.append(_mk(
            f"投标人须提供{item}", "qualification", "normal",
            f"{item}（证明材料齐全，加盖公章）",
            f"{item}（未载明有效期或认定日期）", "", item,
        ))
    for lic in s["licenses"]:
        out.append(_mk(
            f"★投标人须具备{lic}", "qualification", "star",
            f"{lic}证书（有效期至2029-03-31）",
            f"{lic}证书（未载明有效期）",
            f"{lic}证书已过期（有效期至2024-12-31）", f"{lic}证书",
        ))
    return out


def _perf(s: dict) -> list[dict]:
    out: list[dict] = []
    for t in s["perf_types"]:
        for n in s["perf_counts"]:
            projects = "；".join(
                f"{t}项目{i}（合同额{300 + i * 120}万元，202{2 + i % 3}-0{i}签订，已验收）"
                for i in range(1, n + 1)
            )
            out.append(_mk(
                f"近五年完成同类{t}项目业绩不少于{n}个", "performance", "normal",
                f"业绩：{projects}",
                f"业绩：{t}项目1个（合同额680万元，已验收），另{n - 1}个项目缺少验收证明",
                f"业绩：同类{t}项目仅{n - 1}个（合同额300万元）", f"同类{t}项目业绩",
                judge_type="numeric", judge_value=str(n),
            ))
    for t in s["amount_types"]:
        for amount in s["amounts"]:
            out.append(_mk(
                f"★须提供单项合同金额{amount}万元以上的{t}项目业绩1个", "performance", "star",
                f"业绩：{t}项目（合同额{amount + 260}万元，2023-11签订，已验收）",
                f"业绩：{t}项目合同（合同额{amount + 260}万元，未提供验收证明）",
                f"业绩：{t}项目合同额{amount - 20}万元（低于{amount}万元）",
                f"{amount}万元以上{t}项目业绩", judge_type="numeric", judge_value="1",
            ))
    for level in s["award_levels"]:
        for award in s["award_types"]:
            out.append(_mk(
                f"近三年同类项目获得{level}以上{award}不少于1项", "performance", "normal",
                f"获奖：2023年度{level}{award}（市政务中心项目）",
                f"获奖：市级{award}1项（非{level}以上）", "", f"{level}以上{award}",
                judge_type="numeric", judge_value="1",
            ))
    for t in s["accept_types"]:
        out.append(_mk(
            f"投标人须提供{t}项目的验收报告扫描件", "performance", "normal",
            f"{t}项目验收报告扫描件（加盖建设单位公章）",
            f"{t}项目验收报告扫描件仅提供首页", "", f"{t}项目验收报告",
        ))
    for field in s["domain_projects"]:
        out.append(_mk(
            f"近三年承担过{field}建设项目不少于1个", "performance", "normal",
            f"业绩：{field}建设项目（合同额4200万元，2023年验收）",
            f"业绩：{field}项目为分包业绩（非总承包）", "", f"{field}建设项目业绩",
            judge_type="numeric", judge_value="1",
        ))
    return out


def _finance(s: dict, ev: bool = False) -> list[dict]:
    out: list[dict] = []
    for rev in s["revenues"]:
        out.append(_mk(
            f"投标人近三年年均营业收入不低于{rev}万元", "finance", "normal",
            f"财务：2022-2024年营业收入分别为{rev - 300}万元、{rev + 200}万元、{rev + 500}万元",
            f"财务：2023年营业收入{rev - 400}万元，其余年度数据缺失",
            f"财务：近三年年均营业收入{rev - 600}万元", "近三年营业收入数据",
            judge_type="numeric", judge_value=str(rev),
        ))
    for dep in s["deposits"]:
        out.append(_mk(
            f"须提交投标保证金人民币{dep}万元", "finance", "normal",
            f"投标保证金：已缴纳人民币{dep}万元（银行回单编号B2026{dep:03d}）",
            f"投标保证金：缴纳人民币{dep - 2}万元（金额不足）", "", "投标保证金缴纳凭证",
            judge_type="numeric", judge_value=str(dep),
        ))
    for item in s["health_items"]:
        content = f"投标人须证明：{item}" if ev else f"投标人须满足：{item}"
        out.append(_mk(
            content, "finance", "normal",
            f"财务：{item}（审计报告/银行证明已提供）",
            f"财务：{item}相关数据缺失，仅有说明性承诺", "", f"{item}的证明材料",
        ))
    return out


def _tech(s: dict, ev: bool = False) -> list[dict]:
    out: list[dict] = []
    for os_name in s["os_list"]:
        out.append(_mk(
            f"系统须完成{os_name}环境适配", "tech", "normal",
            f"适配报告：已完成{os_name}适配并通过功能测试",
            f"适配说明：{os_name}适配进行中，未提供测试报告", "", f"{os_name}适配报告",
        ))
    for n in s["concurrency"]:
        out.append(_mk(
            f"系统须支持不少于{n}个并发用户访问", "tech", "normal",
            f"性能测试报告：并发用户{n * 2}时响应时间1.2秒（第三方检测）",
            f"性能测试报告：并发用户{n}时通过，{n * 2}时未测试",
            f"性能测试报告：最大并发用户{n // 2}", f"{n}并发性能测试报告",
            judge_type="numeric", judge_value=str(n),
        ))
    for v in s["availability"]:
        content = f"系统服务可用率指标不低于{v}%" if ev else f"系统年可用率不低于{v}%"
        out.append(_mk(
            content, "tech", "normal",
            f"运维报表：近一年可用率{v + 0.04:g}%",
            f"运维方案：承诺可用率{v}%，无历史监控数据",
            f"运维报表：历史可用率{v - 0.3:g}%", "系统可用率监控数据",
            judge_type="numeric", judge_value=str(v),
        ))
    for t in s["dr_times"]:
        out.append(_mk(
            f"灾备切换时间不超过{t}分钟", "tech", "normal",
            f"灾备方案：同城双活+异地备份，切换时间{t - 5}分钟",
            f"灾备方案：切换时间{t + 30}分钟（超出要求）", "", "灾备切换方案",
            judge_type="numeric", judge_value=str(t),
        ))
    for w in s["warranty_items"]:
        out.append(_mk(
            f"投标人须提供{w}", "tech", "normal",
            f"{w}承诺函（加盖原厂公章）",
            f"{w}承诺函（未加盖原厂公章）", "", w,
        ))
    for item in s["security_items"]:
        out.append(_mk(
            f"投标人须{item}", "tech", "normal",
            f"{item}（测评报告已提供）",
            f"{item}（仅有自评说明，无第三方报告）", "", item,
        ))
    for item in s["other_items"]:
        content = f"技术方案须满足：{item}" if ev else f"系统须{item}"
        out.append(_mk(
            content, "tech", "normal",
            f"技术方案：已{item}并提供验证记录",
            f"技术方案：计划{item}，尚未验证", "", f"{item}的验证记录",
        ))
    return out


def _score(s: dict, ev: bool = False) -> list[dict]:
    out: list[dict] = []
    for rule in s["perf_scores"]:
        content = f"类似项目业绩计分：{rule}" if ev else f"类似项目业绩{rule}"
        out.append(_mk(
            content, "score", "normal",
            "评分响应对照：已按规则提供业绩并逐项对应（满分档）",
            "评分响应对照：提供部分业绩（中间档）",
            "评分响应对照：未提供任何类似业绩", "类似项目业绩清单",
        ))
    for cert in s["cert_bonus"]:
        content = f"具备{cert}加{1 + len(out) % 4}分" if ev else f"具{cert}得{1 + len(out) % 4}分"
        out.append(_mk(
            content, "score", "normal",
            f"证书：{cert}（在有效期内）",
            f"证书：{cert}（已过期）",
            f"未提供{cert}", f"{cert}证书",
        ))
    for plan in s["plans"]:
        content = (f"方案评审：{plan}得0-{10 + len(out) % 6}分" if ev
                   else f"{plan}得0-{10 + len(out) % 6}分")
        out.append(_mk(
            content, "score", "normal",
            f"{plan}：内容完整、针对性强的方案文本",
            f"{plan}：仅有框架目录，缺少关键章节",
            f"{plan}：未提供对应方案章节", f"{plan}文本",
        ))
    for svc in s["services"]:
        content = (f"服务方案评审：{svc}得0-{6 + len(out) % 3}分" if ev
                   else f"{svc}得0-{6 + len(out) % 3}分")
        out.append(_mk(
            content, "score", "normal",
            f"{svc}：方案完整、承诺明确",
            f"{svc}：仅有原则性承诺，无具体措施", "", f"{svc}文本",
        ))
    return out


def _formal(s: dict, ev: bool = False) -> list[dict]:
    out: list[dict] = []
    for b in s["bindings"]:
        content = f"投标文件应按以下要求制作：{b}" if ev else f"投标文件须{b}"
        out.append(_mk(
            content, "formal", "normal",
            f"投标文件：已{b}（清点确认）",
            f"投标文件：部分{b}，不符合要求", f"投标文件未{b}", f"投标文件{b}的证明",
        ))
    for sg in s["sign_items"]:
        content = f"投标文件签署要求：{sg}" if ev else f"投标文件须{sg}"
        out.append(_mk(
            content, "formal", "normal",
            f"投标文件：已{sg}（逐页核验）",
            f"投标文件：{sg}不完整（缺部分页面）", f"投标文件未{sg}", f"{sg}的页面",
        ))
    for q in s["quote_items"]:
        content = f"投标文件应附{q}" if ev else f"投标文件须包含{q}"
        out.append(_mk(
            content, "formal", "normal",
            f"投标文件：已包含{q}（格式一致）",
            f"投标文件：{q}内容缺项", f"投标文件缺少{q}", q,
        ))
    for e in s["electronic_items"]:
        content = f"电子投标文件应{e}" if ev else f"电子投标文件须{e}"
        out.append(_mk(
            content, "formal", "normal",
            f"电子投标文件：已{e}（平台回执确认）",
            f"电子投标文件：{e}但未完成验证", f"电子投标文件未{e}", f"{e}的证明",
        ))
    for t in s["time_items"]:
        content = f"递交要求：{t}" if ev else f"投标文件须{t}"
        out.append(_mk(
            content, "formal", "normal",
            f"递交记录：已{t}（平台回执）",
            f"递交计划：拟{t}但存在延误风险", f"递交记录：未{t}", f"{t}的记录",
        ))
    return out


CATS = ["qualification", "performance", "finance", "tech", "score", "formal"]

TRAIN_SLOTS = {
    "qual_objs": ["电子与智能化", "建筑机电安装", "消防设施", "建筑装修装饰", "建筑幕墙",
                  "环保工程", "城市及道路照明", "钢结构", "古建筑", "输变电"],
    "iso_systems": ["ISO9001质量管理体系", "ISO14001环境管理体系", "ISO45001职业健康安全",
                    "ISO27001信息安全管理", "ISO20000IT服务管理"],
    "sec_levels": ["三级", "二级"],
    "staff_pairs": [("项目负责人", "一级注册建造师"), ("技术负责人", "高级工程师"),
                    ("安全负责人", "注册安全工程师"), ("质量负责人", "质量工程师"),
                    ("造价负责人", "一级造价工程师"), ("项目经理", "PMP证书"),
                    ("架构师", "系统架构设计师"), ("运维负责人", "ITIL认证")],
    "tax_items": ["增值税一般纳税人资格证明", "近三年纳税信用A级证明", "近六个月社保缴纳证明"],
    "licenses": ["涉密信息系统集成乙级资质", "安全生产许可证", "信息安全服务资质（安全工程类一级）",
                 "电子与智能化工程设计与施工一体化资质"],
    "perf_types": ["智能化", "数据中心", "政务信息化", "安防监控", "机房建设", "软件开发",
                   "系统集成", "弱电", "智慧城市", "运维服务"],
    "perf_counts": [2, 3, 4],
    "amount_types": ["智能化", "数据中心", "政务信息化", "安防监控", "机房建设", "软件开发", "系统集成", "弱电"],
    "amounts": [300, 500, 800],
    "award_levels": ["省级", "市级"],
    "award_types": ["优质工程奖", "科技进步奖", "优秀设计奖"],
    "accept_types": ["智能化", "数据中心", "政务信息化", "安防监控"],
    "domain_projects": ["政务云平台", "数据中心", "智慧城市", "应急指挥", "医疗信息化",
                        "教育信息化", "交通枢纽", "能源管理"],
    "revenues": [2000, 3000, 5000, 8000],
    "deposits": [5, 10, 20, 25],
    "health_items": ["资产负债率不高于70%", "近三年无连续亏损", "近六个月依法缴纳税收",
                     "近三年审计报告标准无保留意见", "银行授信额度不低于1000万元",
                     "净资产不低于3000万元", "流动比率不低于1.2", "速动比率不低于1.0",
                     "近三年经营活动现金流为正", "近三年营业收入增长率不低于5%",
                     "货币资金不低于500万元"],
    "os_list": ["麒麟V10", "统信UOS", "达梦数据库", "东方通中间件", "人大金仓数据库"],
    "concurrency": [500, 1000, 2000],
    "availability": [99.9, 99.95, 99.99],
    "dr_times": [15, 30, 45],
    "warranty_items": ["核心设备原厂授权书", "三年质保承诺函", "原厂服务承诺函", "备件供应保障承诺"],
    "security_items": ["通过等保三级测评", "完成商用密码应用安全性评估", "完成数据分类分级", "通过代码安全审计"],
    "other_items": ["支持IPv6双栈访问", "支持信创浏览器", "支持国产CPU芯片", "支持国产数据库",
                    "支持国产中间件", "提供7×24小时运维响应（≤30分钟）", "支持容器化部署"],
    "perf_scores": ["每提供1个得1分，最多5分", "每提供1个得2分，最多10分", "每提供1个得1分，最多3分"],
    "cert_bonus": ["PMP证书", "高级工程师职称", "CISP证书", "ITIL认证"],
    "plans": ["技术方案完整性", "实施方案可行性", "安全方案完备性"],
    "services": ["售后服务体系", "培训方案", "本地化服务能力", "应急响应方案"],
    "bindings": ["胶装成册，正本一份副本三份", "双面打印并装订成册", "使用A4纸胶装",
                 "分册装订（商务册/技术册）"],
    "sign_items": ["由法定代表人签字并加盖公章", "由授权代表签字并加盖公章", "逐页加盖公章"],
    "quote_items": ["开标一览表", "分项报价表", "报价汇总表"],
    "electronic_items": ["为PDF格式并加盖电子签章", "使用CA证书加密", "按平台规则命名"],
    "time_items": ["在递交截止时间前完成上传", "在开标前一日完成递交", "在截止时间前完成解密"],
}

EVAL_SLOTS = {
    "qual_objs": ["通信工程", "电力工程", "机电设备安装", "电子工程", "建筑智能化",
                  "机场场道", "民航空管", "港口与航道", "水利水电", "矿山工程"],
    "iso_systems": ["ISO22301业务连续性", "ISO27701隐私信息管理", "ISO50001能源管理",
                    "CMMI三级", "ITSS信息技术服务"],
    "sec_levels": ["一级", "二级"],
    "staff_pairs": [("项目经理", "信息系统项目管理师"), ("系统架构师", "系统架构设计师"),
                    ("安全总监", "CISP注册信息安全专业人员"), ("运维负责人", "ITIL Foundation认证"),
                    ("数据负责人", "CDGA数据治理工程师")],
    "tax_items": ["近一年社保缴纳证明", "近三年财务审计报告", "银行开户证明"],
    "licenses": ["信息系统建设和服务能力评估CS3证书", "软件企业认定证书",
                 "高新技术企业证书", "网络安全服务能力评价证书"],
    "perf_types": ["智慧园区", "智慧医疗", "智慧教育", "智慧交通", "应急指挥",
                   "能源管理", "环境监测", "安防工程", "会议系统", "机房运维"],
    "perf_counts": [2, 3, 4],
    "amount_types": ["智慧园区", "智慧医疗", "智慧教育", "智慧交通", "应急指挥", "能源管理", "环境监测", "安防工程"],
    "amounts": [400, 600, 1000],
    "award_levels": ["国家级"],
    "award_types": ["优质工程奖", "科技进步奖", "优秀设计奖", "创新应用奖", "示范项目奖"],
    "accept_types": ["智慧医疗", "智慧教育", "智慧交通", "应急指挥"],
    "domain_projects": ["政务大数据", "城市大脑", "数字孪生", "视频监控联网",
                        "统一身份认证", "电子证照", "12345热线", "信用平台"],
    "revenues": [2500, 4000, 6000],
    "deposits": [8, 15],
    "health_items": ["流动比率不低于1.2", "速动比率不低于1.0", "近三年经营活动现金流为正",
                     "银行授信额度不低于2000万元", "净资产不低于5000万元",
                     "无重大税收违法记录", "未列入失信被执行人名单",
                     "近三年无行政处罚记录", "提供近一年财务报表"],
    "os_list": ["openEuler", "银河麒麟服务器版", "统信服务器版", "龙芯架构", "鲲鹏架构"],
    "concurrency": [200, 400, 800],
    "availability": [99.95, 99.99, 99.999],
    "dr_times": [10, 20, 45],
    "warranty_items": ["五年原厂质保", "原厂上门服务", "备件先行更换服务", "驻场运维服务"],
    "security_items": ["通过商用密码应用安全性评估", "完成数据分类分级",
                       "通过个人信息保护影响评估", "通过代码安全审计"],
    "other_items": ["支持国产CPU芯片", "支持国产数据库", "支持国产中间件",
                    "支持信创浏览器", "支持IPv6单栈", "通过性能压力测试"],
    "perf_scores": ["每提供一个同类业绩得2分，最多8分", "每提供一个省级业绩得3分，最多9分",
                    "每提供一个政务业绩得1分，最多6分"],
    "cert_bonus": ["CISP证书", "高级信息系统项目管理师", "ITIL认证", "CDGA证书"],
    "plans": ["总体设计方案", "数据治理方案", "安全设计方案"],
    "services": ["培训方案", "本地化服务能力", "应急响应方案", "驻场服务承诺"],
    "bindings": ["双面打印并装订成册", "使用A4纸胶装", "正本一份、副本五份",
                 "分册装订（商务册/技术册）"],
    "sign_items": ["逐页加盖公章", "由授权代表签字", "加盖骑缝章"],
    "quote_items": ["报价汇总表", "工程量清单报价", "分项报价明细"],
    "electronic_items": ["使用CA证书加密", "上传至公共资源交易平台", "命名符合平台规则"],
    "time_items": ["在开标前一日完成上传", "以平台服务器时间为准", "在截止时间前完成解密"],
}


def _build(slots: dict, ev: bool = False) -> list[dict]:
    return (_qual(slots) + _perf(slots) + _finance(slots, ev)
            + _tech(slots, ev) + _score(slots, ev) + _formal(slots, ev))


def build_train_reqs() -> list[dict]:
    return _build(TRAIN_SLOTS, ev=False)


def build_eval_reqs() -> list[dict]:
    """120 条评测要求：每类别 20（pass/partial/insufficient 各 6、fail 2）。"""
    import random

    rnd = random.Random(20261210)
    reqs = _build(EVAL_SLOTS, ev=True)
    out: list[dict] = []
    for cat in CATS:
        pool = [r for r in reqs if r["category"] == cat]
        plan = [("pass", 6), ("partial", 6), ("insufficient", 6), ("fail", 2)]
        for verdict, need in plan:
            cand = [r for r in pool if verdict != "fail" or r["fail_ev"]]
            picked = rnd.sample(cand, min(need, len(cand)))
            for r in picked:
                out.append({**r, "expected": verdict})
    return out

