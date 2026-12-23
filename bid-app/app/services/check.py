"""符合性自查领域服务：单条判定、LLM 批量判定、企业资质匹配与法规引用。

从 app.api.bidding 拆出，供 HTTP 路由与 LangGraph 流水线共用（避免流水线反向依赖 API 层）。
"""
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime

from app.core import llm
from app.core.config import get_settings
from app.core.llm import parse_llm_array
from app.core.money import parse_amount_wan
from app.models.bidding import CompanyCert, CompanyPerformance

settings = get_settings()
# 批量判定切片：单次超长 prompt 易超时/截断，分批并行降低尾延迟与失败率
LLM_CHECK_BATCH_SIZE = max(5, min(60, int(os.getenv("BIDAI_CHECK_BATCH_SIZE", "25"))))
LLM_CHECK_WORKERS = max(1, min(4, int(os.getenv("BIDAI_CHECK_WORKERS", "4"))))

CERT_LEVELS = ("特级", "一级", "二级", "三级", "甲级", "乙级")

# judge_path 枚举（docs/05-数据库设计.md §4.5）：规则计算 / 检索 / LLM 判定 / 人工裁决
JUDGE_PATH_CALC = "calc"
JUDGE_PATH_RAG = "rag"
JUDGE_PATH_LLM = "llm"
JUDGE_PATH_HUMAN = "human"
JUDGE_PATHS = (JUDGE_PATH_CALC, JUDGE_PATH_RAG, JUDGE_PATH_LLM, JUDGE_PATH_HUMAN)

# requirement_item.category 枚举（docs/05 §4.3）：与抽取规则、法规关键词共用同一份类别定义
REQUIREMENT_CATEGORIES = ("qualification", "performance", "finance", "tech", "formal", "score")


def is_deterministic_requirement(req) -> bool:
    """数值类（judge_type=numeric）与形式类（formal）走确定性路径，不采用 LLM 批量结论。"""
    return attr_of(req, "category") == "formal" or attr_of(req, "judge_type") == "numeric"


def is_rag_requirement(req) -> bool:
    """文档证明类（judge_type=document）按 docs/06 §3.2 走检索路径，不采用 LLM 批量结论。"""
    return attr_of(req, "judge_type") == "document"


def llm_eligible_requirement(req) -> bool:
    """可参与 LLM 批量判定的要求：非形式类、非数值类、非文档证明类（后三类走确定性/检索路径）。"""
    return not (is_deterministic_requirement(req) or is_rag_requirement(req))


def judge_route(req) -> str:
    """判定路径路由（docs/06 §3.2）。

    形式类先走废标预检项（记 rag 并人工核对）；数值类→规则计算（calc）；
    文档证明类→企业资料检索（rag）；其余→LLM 批量判定（llm）。
    """
    if attr_of(req, "category") == "formal":
        return JUDGE_PATH_RAG
    judge_type = attr_of(req, "judge_type")
    if judge_type == "numeric":
        return JUDGE_PATH_CALC
    if judge_type == "document":
        return JUDGE_PATH_RAG
    return JUDGE_PATH_LLM

_CN_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def formal_precheck_name(content: str | None) -> str:
    """形式要求对应的废标预检项名称（全项目单一生成口径）。"""
    return f"响应：{(content or '')[:60]}"


def parse_period_years(text: str | None) -> int | None:
    """从要求文本解析「近N年」期限（支持阿拉伯与中文数字）。"""
    match = re.search(r"近\s*([0-9一二两三四五六七八九十]+)\s*年", text or "")
    if not match:
        return None
    raw = match.group(1)
    if raw.isdigit():
        return int(raw)
    if len(raw) == 1:
        return _CN_DIGITS.get(raw)
    if raw.startswith("十"):
        return 10 + _CN_DIGITS.get(raw[1:], 0)
    if "十" in raw:
        tens, ones = raw.split("十", 1)
        return (_CN_DIGITS.get(tens, 1) * 10) + (_CN_DIGITS.get(ones, 0) if ones else 0)
    return None


def parse_date_value(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def valid_performances(
    performances: list,
    content: str | None = None,
    as_of: date | None = None,
    default_years: int | None = None,
) -> list:
    """按「近N年」要求与截止日回算业绩时效（PRD F5）。

    仅有明确签订日期且早于截止线的业绩会被剔除；无签订日期的历史数据保留（无法判定时效）。
    """
    years = parse_period_years(content)
    if years is None:
        years = default_years
    if not years:
        return list(performances)
    cutoff = period_cutoff(as_of or date.today(), years)
    out = []
    for perf in performances:
        signed = parse_date_value(attr_of(perf, "sign_date"))
        if signed is None or signed >= cutoff:
            out.append(perf)
    return out


def period_cutoff(as_of: date, years: int) -> date:
    """「近N年」截止线：按自然年回退（2 月 29 日退化为 2 月 28 日）。

    全项目统一口径，判定侧与业绩时效接口共用，避免两处算法漂移。
    """
    try:
        return as_of.replace(year=as_of.year - years)
    except ValueError:  # 2 月 29 日
        return as_of.replace(year=as_of.year - years, day=28)

CHECK_PROMPT = """你是招投标符合性审查专家。对照"企业资料"，逐条判定每项投标要求是否满足。
verdict 只能取：pass（资料明确满足）/ partial（部分满足或有差距）/ fail（明确不满足）/ insufficient（资料不足以判定）。
reason 用80字内说明判定依据；company_evidence 只能引用【企业资料】清单中实际出现的材料名称，没有则空字符串。
判定纪律（必须遵守）：
1. 只依据【企业资料】判定，禁止臆测资料的存在或内容；
2. 要求涉及的材料在【企业资料】中不存在时，一律判 insufficient，不得判 partial 或 pass；
3. 材料存在但关键信息缺失（如有效期、金额、编号）时判 partial，并在 reason 说明缺什么；
4. 形式类要求（签字盖章/密封/份数）判定为 insufficient 并在 reason 提示需递交前人工核对。
只输出JSON数组，不要解释或代码块：
[{"content": "要求原文前20字", "verdict": "...", "reason": "...", "company_evidence": "..."}]"""


def attr_of(obj, name, default=""):
    """兼容 ORM 对象与 dict/Proxy。"""
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def match_cert(req_content: str, certs: list[CompanyCert], as_of: date | None = None) -> CompanyCert | None:
    """资质要求与企业证书做包含匹配：优先等级词命中，其次泛“资质/证书”命中；过期证书不参与匹配。"""
    levels = [lv for lv in CERT_LEVELS if lv in req_content]
    today = as_of or date.today()
    for cert in certs:
        valid_until = attr_of(cert, "valid_until")
        if isinstance(valid_until, str):
            # LangGraph state 中的证书是可序列化 dict，日期为 ISO 字符串
            try:
                valid_until = date.fromisoformat(valid_until[:10]) if valid_until else None
            except ValueError:
                valid_until = None
        if valid_until and valid_until < today:
            continue
        name = attr_of(cert, "cert_name") or ""
        if levels and any(lv in name for lv in levels):
            return cert
        if not levels and ("资质" in req_content) and ("资质" in name or "证书" in name):
            return cert
    return None


def _resolve_as_of(req, db, as_of: date | None) -> date | None:
    if as_of is not None:
        return as_of
    project_id = getattr(req, "project_id", None)
    if db is None or not project_id:
        return None
    try:
        from app.models.tender import TenderProject

        project = db.get(TenderProject, project_id)
        return project.submit_deadline if project is not None else None
    except Exception:  # noqa: BLE001
        return None


def judge_requirement(
    req,
    certs: list[CompanyCert],
    performances: list[CompanyPerformance],
    db=None,
    precheck_names: set[str] | None = None,
    as_of: date | None = None,
    profile: dict | None = None,
    company_materials: set[str] | None = None,
) -> tuple[str, str, str, str]:
    """单条要求判定，返回 (verdict, judge_path, reason, company_evidence)。

    判定路径按 docs/06 §3.2 分流：形式类→废标预检项，数值类→规则计算(calc)，
    文档证明类→企业资料检索(rag)，其余（布尔类）优先采用 LLM 批量结论，规则侧兜底。
    业绩/证书时效统一按投标截止日（cutoff）回算。
    """
    category = attr_of(req, "category")
    cutoff = _resolve_as_of(req, db, as_of)
    route = judge_route(req)
    if route == JUDGE_PATH_CALC:
        return _judge_numeric(req, category, certs, performances, profile, cutoff)
    if route == JUDGE_PATH_RAG and category != "formal":
        return _judge_document(req, category, certs, performances, cutoff, company_materials)
    # 形式类（route=rag 但 category=formal）走废标预检项，其余布尔类规则兜底
    return _judge_boolean(req, category, certs, performances, precheck_names, cutoff, company_materials)


def _judge_numeric(req, category, certs, performances, profile, cutoff) -> tuple[str, str, str, str]:
    """数值类要求：与结构化资料精确比对（业绩数量/资质证书/财务指标），统一走 calc 路径。"""
    threshold = int(req.judge_value) if (req.judge_value or "").isdigit() else 0
    if category == "performance":
        if threshold <= 0:
            return "insufficient", JUDGE_PATH_CALC, "要求中的数值阈值无法解析，请人工判定", ""
        valid = valid_performances(performances, req.content, cutoff)
        count = len(valid)
        period = parse_period_years(req.content)
        scope = f"近{period}年" if period else ""
        # 证据引用具体业绩名（可直接定位到企业业绩语料），计数与阈值放在理由中
        names = "；".join(
            str(attr_of(p, "project_name") or "") for p in valid[:3] if attr_of(p, "project_name")
        )
        evidence = f"{names}；有效业绩 {count} 条（要求不少于 {threshold} 个）" if names else ""
        if count >= threshold:
            return "pass", JUDGE_PATH_CALC, f"{scope}业绩数量 {count} 满足不少于 {threshold} 的要求", evidence
        if count > 0:
            return "partial", JUDGE_PATH_CALC, f"{scope}业绩数量 {count} 不足 {threshold}，需补充业绩或争取澄清", evidence
        return "fail", JUDGE_PATH_CALC, f"企业{scope}无有效业绩，无法满足业绩数量要求", evidence
    if category == "qualification":
        cert = match_cert(req.content, certs, cutoff)
        if cert:
            return "pass", JUDGE_PATH_CALC, "资质证书匹配", attr_of(cert, "cert_name")
        return "insufficient", JUDGE_PATH_CALC, "资质数量要求暂无法自动比对，请人工判定", ""
    if category == "finance":
        return _judge_finance_numeric(req, profile)
    return "insufficient", JUDGE_PATH_CALC, f"{category} 类数值要求暂无自动比对资料，请人工判定", ""


def _qualification_verdict(content, certs, cutoff) -> tuple[str, str, str]:
    """资质要求判定（结构化证书匹配）：返回 (verdict, reason, evidence)。"""
    if not certs:
        return "insufficient", "企业资质库为空，请先录入资质证书", ""
    cert = match_cert(content, certs, cutoff)
    if cert:
        return "pass", "资质证书匹配", attr_of(cert, "cert_name")
    return "fail", "资质库中未找到匹配等级/名称的证书", "; ".join(
        str(attr_of(c, "cert_name")) for c in certs[:5]
    )


def _performance_verdict(content, performances, cutoff) -> tuple[str, str, str]:
    """业绩要求判定（结构化业绩匹配）：返回 (verdict, reason, evidence)。"""
    if not performances:
        return "insufficient", "企业业绩库为空，请先录入业绩", ""
    valid = valid_performances(performances, content, cutoff)
    pool = valid or performances
    hit = [
        attr_of(p, "project_name")
        for p in pool
        if any(w and w in str(attr_of(p, "project_name")) for w in re.findall(r"[\u4e00-\u9fa5]{2,6}", content))
    ]
    evidence = "; ".join(hit[:3]) if hit else "; ".join(str(attr_of(p, "project_name")) for p in pool[:3])
    if not valid and parse_period_years(content):
        return "fail", "企业无满足时效要求的业绩", ""
    return "pass", "存在可对应的企业业绩", evidence


# 财务指标 → 企业画像字段与口径（金额统一按万元比对，人数按人）；标签与语料文本保持一致
FINANCE_METRIC_RULES = (
    ("注册资本", ("注册资本", "注册资金"), "registered_capital", "money"),
    ("营业收入", ("营业收入", "营业总收入", "营收", "年营业额"), "revenue_last_year", "money"),
    ("总资产", ("总资产", "资产总额"), "total_assets", "money"),
    ("员工人数", ("员工人数", "员工数", "从业人员", "职工人数"), "employees", "count"),
)
# 阈值解析：方向词在前（允许“人民币”修饰）与方向词在后（500万元以上）两种写法
_PREFIX_THRESHOLD_RE = re.compile(
    r"(不低于|不少于|至少|达到|超过|不超过|不高于|不得超过|≥|>=|≤|<=)\s*(?:人民币|RMB|￥|¥)?\s*"
    r"([\d,]+(?:\.\d+)?)\s*(亿元|亿|万元|万|元|人|名)?"
)
_SUFFIX_THRESHOLD_RE = re.compile(
    r"([\d,]+(?:\.\d+)?)\s*(亿元|亿|万元|万|元|人|名)?\s*(及以上|以上|及以下|以下|以内)"
)
_UNIT_IN_TEXT_RE = re.compile(r"[\d,]+\s*(亿元|亿|万元|万|元|人|名)")
_THRESHOLD_FALLBACK_RE = re.compile(r"[\d,]+(?:\.\d+)?")
_UPPER_PREFIX_WORDS = ("不超过", "不高于", "不得超过", "≤", "<=")
_UPPER_SUFFIX_WORDS = ("及以下", "以下", "以内")


def _parse_finance_threshold(content: str, judge_value: str | None):
    """解析财务/人数阈值，返回 (upper, raw_value, unit) 或 None。"""
    match = _PREFIX_THRESHOLD_RE.search(content)
    if match:
        word, raw, unit = match.group(1), match.group(2), match.group(3) or ""
        return word in _UPPER_PREFIX_WORDS, float(raw.replace(",", "")), unit
    match = _SUFFIX_THRESHOLD_RE.search(content)
    if match:
        raw, unit, word = match.group(1), match.group(2) or "", match.group(3)
        return word in _UPPER_SUFFIX_WORDS, float(raw.replace(",", "")), unit
    # 回退抽取阶段写入的 judge_value（如“500”），单位就近从原文解析；
    # 仅“不超过/不高于/不得超过/≤”等前缀方向词可判定上限，
    # 避免“注册资本500万元，并附以下材料”这类无关“以下”把比较方向判反。
    raw_judge = (judge_value or "").strip().replace(",", "")
    if raw_judge and _THRESHOLD_FALLBACK_RE.fullmatch(raw_judge):
        unit_match = _UNIT_IN_TEXT_RE.search(content)
        unit = unit_match.group(1) if unit_match else ""
        upper = any(w in content for w in _UPPER_PREFIX_WORDS)
        return upper, float(raw_judge), unit
    return None


def _metrics_in(text: str) -> list[tuple]:
    """文本中出现的财务指标规则（按定义顺序）。"""
    return [rule for rule in FINANCE_METRIC_RULES if any(alias in text for alias in rule[1])]


def _finance_segments(content: str) -> list[str]:
    """按中文/英文标点（含顿号）与并列连词拆分财务条款分句。"""
    return [seg.strip() for seg in re.split(r"[，,;；、\n]|并且|且", content) if seg.strip()]


def _eval_finance_metric(rule, parsed, profile: dict | None) -> tuple[str, str, str, str]:
    """按单个财务指标规则比对画像，返回 (verdict, judge_path, reason, evidence)。"""
    label, _aliases, field, kind = rule
    upper, raw_value, unit = parsed
    actual_raw = (profile or {}).get(field)
    if kind == "money":
        if not unit or "人" in unit or "名" in unit:
            return "insufficient", JUDGE_PATH_CALC, f"{label}要求未标明金额单位，请人工判定", ""
        threshold = parse_amount_wan(f"{raw_value:g}{unit}")
        actual = parse_amount_wan(actual_raw) if actual_raw not in (None, "") else None
        unit_text = "万元"
    else:
        threshold = raw_value
        try:
            actual = float(actual_raw) if actual_raw not in (None, "") else None
        except (TypeError, ValueError):
            actual = None
        unit_text = "人"
    if threshold is None:
        return "insufficient", JUDGE_PATH_CALC, f"{label}要求阈值无法解析，请人工判定", ""
    if actual is None:
        return "insufficient", JUDGE_PATH_CALC, f"企业画像缺少{label}数据，请先补录后再判定", ""
    ok = actual <= threshold if upper else actual >= threshold
    relation = "不超过" if upper else "不低于"
    # 证据写成画像语料中的原文片段（“注册资本 1000万元”），保证双侧引用可定位
    evidence = f"{label} {actual_raw}"
    if ok:
        return "pass", JUDGE_PATH_CALC, f"{label} {actual:g}{unit_text} 满足{relation} {threshold:g}{unit_text}", evidence
    return "fail", JUDGE_PATH_CALC, f"{label} {actual:g}{unit_text} 未满足{relation} {threshold:g}{unit_text}", evidence


def _judge_finance_numeric(req, profile: dict | None) -> tuple[str, str, str, str]:
    """财务/人数类数值要求：与企业画像（注册资本/营收/总资产/员工数）比对（PRD F5 画像参与判定）。

    多指标条款按分句逐项比对（每个指标使用本分句阈值，不共用 judge_value）；
    同一分句含多个指标或无法逐项解析时返回 insufficient，避免张冠李戴。
    """
    content = req.content or ""
    all_rules = _metrics_in(content)
    if not all_rules:
        return "insufficient", JUDGE_PATH_CALC, "财务类数值要求未识别具体指标，请人工判定", ""
    segments = _finance_segments(content)
    seg_rules: list[tuple[str, tuple]] = []
    for seg in segments:
        rules = _metrics_in(seg)
        if len(rules) > 1:
            return "insufficient", JUDGE_PATH_CALC, "条款包含多项财务指标且无法按分句对应阈值，请拆分或人工判定", ""
        if rules:
            seg_rules.append((seg, rules[0]))

    if len(all_rules) == 1:
        rule = all_rules[0]
        seg_text = next((seg for seg, r in seg_rules if r[0] == rule[0]), content)
        parsed = _parse_finance_threshold(seg_text, None)
        if parsed is None:
            # 回退 judge_value 时只在本指标所属分句内判断方向/单位，
            # 避免同句其他指标（如“资产负债率不超过70%”）的“不超过”把方向判反
            parsed = _parse_finance_threshold(seg_text, attr_of(req, "judge_value"))
        if parsed is None:
            return "insufficient", JUDGE_PATH_CALC, f"{rule[0]}要求未解析出数值阈值，请人工判定", ""
        return _eval_finance_metric(rule, parsed, profile)

    if len(seg_rules) < len(all_rules):
        return "insufficient", JUDGE_PATH_CALC, "条款包含多项财务指标但无法逐项解析阈值，请拆分或人工判定", ""
    results = []
    for seg, rule in seg_rules:
        parsed = _parse_finance_threshold(seg, None)
        if parsed is None:
            return "insufficient", JUDGE_PATH_CALC, f"{rule[0]}要求未解析出数值阈值，请人工判定", ""
        results.append(_eval_finance_metric(rule, parsed, profile))
    verdicts = [r[0] for r in results]
    reason = "；".join(r[2] for r in results)
    evidence = "；".join(r[3] for r in results if r[3])
    if "fail" in verdicts:
        return "fail", JUDGE_PATH_CALC, reason, evidence
    if "insufficient" in verdicts:
        return "insufficient", JUDGE_PATH_CALC, reason, evidence
    return "pass", JUDGE_PATH_CALC, reason, evidence


def _rag_company_verdict(content: str, allowed_materials: set[str] | None = None) -> tuple[str, str, str, str]:
    """企业材料向量库语义检索兜底（文档证明类与其余类别共用）。

    传入 allowed_materials（当前项目归属人的材料名集合）时只接受正文中命中这些材料的检索结果，
    避免全局 company 向量集合把其他租户的历史材料内容带回判定证据（传空集合则 fail-closed）。
    """
    from app.rag import query as rag_query

    hits = rag_query("company", content, n=3, min_similarity=0.35)
    if allowed_materials is not None:
        hits = [
            h for h in hits if any(name and name in (h.get("document") or "") for name in allowed_materials)
        ]
    if hits:
        names = "；".join(f"{h['metadata'].get('kind', '材料')}：{h['document'][:40]}" for h in hits[:2])
        return "partial", JUDGE_PATH_RAG, f"企业资料库语义匹配到相关材料（相似度 {hits[0]['similarity']:.2f}），建议人工确认", names
    return "insufficient", JUDGE_PATH_RAG, "暂无自动判定规则，且企业资料库未匹配到相关材料，需人工或 LLM 辅助判定", ""


def _judge_document(req, category, certs, performances, cutoff, company_materials=None) -> tuple[str, str, str, str]:
    """文档证明类要求：走企业资料检索路径（结构化资料 + 向量检索），统一记 rag。"""
    content = req.content or ""
    if category == "qualification":
        verdict, reason, evidence = _qualification_verdict(content, certs, cutoff)
        return verdict, JUDGE_PATH_RAG, reason, evidence
    if category == "performance":
        verdict, reason, evidence = _performance_verdict(content, performances, cutoff)
        return verdict, JUDGE_PATH_RAG, reason, evidence
    return _rag_company_verdict(content, company_materials)


def _judge_boolean(
    req, category, certs, performances, precheck_names, cutoff, company_materials=None
) -> tuple[str, str, str, str]:
    """布尔/形式类要求：规则兜底判定（资质证书匹配、业绩对应、形式要求核对废标预检项）。

    形式类预检项的唯一写入点为 check_engine.ensure_formal_prechecks，这里只读预检项名称集合，
    避免判定侧与装配侧重复写库。
    """
    if category == "qualification":
        verdict, reason, evidence = _qualification_verdict(req.content, certs, cutoff)
        return verdict, JUDGE_PATH_CALC, reason, evidence

    if category == "performance":
        verdict, reason, evidence = _performance_verdict(req.content, performances, cutoff)
        return verdict, JUDGE_PATH_CALC, reason, evidence

    if category == "formal":
        name = formal_precheck_name(req.content)
        exists = name in (precheck_names or set())
        # 无论预检项是否已存在，形式要求均需人工在废标清单核对
        reason = (
            "形式要求已在废标清单中，请人工核对"
            if exists
            else "形式要求已生成废标检查项，请在废标清单中人工核对"
        )
        return "insufficient", JUDGE_PATH_RAG, reason, ""

    # 其余类别（tech/score 等）无精确规则可走：企业材料向量库语义检索（按归属材料过滤）
    return _rag_company_verdict(req.content or "", company_materials)


def llm_check_verdicts(
    requirements: list,
    certs: list,
    performances: list,
    staff_certs: list | None = None,
    profile: dict | None = None,
    meta: dict | None = None,
) -> dict[int, dict]:
    """批量 LLM 判定，返回 {requirement_id: {verdict, reason, company_evidence}}；失败返回空 dict。"""
    if not settings.LLM_API_KEY:
        return {}
    cert_lines = [
        f"- {attr_of(c, 'cert_name')}（{attr_of(c, 'cert_level')}，有效期至{attr_of(c, 'valid_until') or '未知'}）" for c in certs
    ] or ["-（空）"]
    perf_lines = [
        f"- {attr_of(p, 'project_name')}（合同额{attr_of(p, 'contract_amount') or '未知'}，签订{attr_of(p, 'sign_date') or '未知'}，"
        f"{'已验收' if attr_of(p, 'acceptance') else '未验收'}）"
        for p in performances
    ] or ["-（空）"]
    staff_lines = [
        f"- {attr_of(s, 'staff_name')}：{attr_of(s, 'cert_name')}（证书号 {attr_of(s, 'cert_no') or '未知'}，"
        f"有效期至{attr_of(s, 'valid_until') or '未知'}）"
        for s in (staff_certs or [])
    ] or ["-（空）"]
    profile_lines = []
    if profile:
        profile_lines = [
            f"- 企业名称：{profile.get('company_name') or '未填写'}",
            f"- 注册资本：{profile.get('registered_capital') or '未填写'}",
            f"- 上年营业收入：{profile.get('revenue_last_year') or '未填写'}",
            f"- 总资产：{profile.get('total_assets') or '未填写'}",
            f"- 员工人数：{profile.get('employees') or 0}",
            f"- 银行资信：{profile.get('bank_credit') or '未填写'}",
        ]
    company_block = (
        f"{CHECK_PROMPT}\n\n【企业资料-资质证书】\n" + "\n".join(cert_lines)
        + "\n【企业资料-人员证书】\n" + "\n".join(staff_lines)
        + "\n【企业资料-基本信息/财务】\n" + ("\n".join(profile_lines) if profile_lines else "-（空）")
        + "\n【企业资料-业绩】\n" + "\n".join(perf_lines)
        + "\n【投标要求】\n"
    )
    batches = [
        requirements[i : i + LLM_CHECK_BATCH_SIZE]
        for i in range(0, len(requirements), LLM_CHECK_BATCH_SIZE)
    ]

    def _judge_batch(batch: list) -> tuple[list, dict]:
        lines = [f"{i+1}. {r.content[:120]}" for i, r in enumerate(batch)]
        batch_meta: dict = {}
        raw = llm.llm_chat(company_block + "\n".join(lines), timeout=180.0, scene="judge", meta=batch_meta)
        return parse_llm_array(raw) or [], batch_meta

    if len(batches) == 1:
        batch_results = [_judge_batch(batches[0])]
    else:
        with ThreadPoolExecutor(max_workers=min(LLM_CHECK_WORKERS, len(batches))) as pool:
            batch_results = list(pool.map(_judge_batch, batches))

    valid_verdicts = {"pass", "partial", "fail", "insufficient"}
    out: dict[int, dict] = {}
    for arr, batch_meta in batch_results:
        if isinstance(meta, dict) and not meta.get("model") and batch_meta.get("model"):
            meta["model"] = batch_meta["model"]
            meta["stub"] = batch_meta.get("stub", False)
        for it in arr:
            if not isinstance(it, dict):
                continue
            verdict = it.get("verdict")
            content_key = str(it.get("content", "")).strip()
            if verdict not in valid_verdicts or not content_key:
                continue
            # 按"要求原文前20字"匹配回 requirement
            for r in requirements:
                if r.content[:20] == content_key or content_key in r.content[:40]:
                    out[r.id] = {
                        "verdict": verdict,
                        "reason": str(it.get("reason", ""))[:200],
                        "company_evidence": str(it.get("company_evidence", ""))[:300],
                    }
                    break
    return out


def _corpus_text(item) -> str:
    """语料条目文本：支持纯字符串或 {"name","text"} 结构。"""
    if isinstance(item, dict):
        return f"{item.get('name', '')} {item.get('text', '')}".strip()
    return str(item or "")


def _corpus_name(item) -> str:
    """语料条目名称（用于回显定位到的材料）。"""
    if isinstance(item, dict):
        return str(item.get("name") or "")
    return str(item or "")


def _locate_company_material(evidence: str, company_corpus: list) -> str:
    """在企业语料中定位证据材料：按分号/换行分段，任一段命中即定位成功，返回材料名。"""
    segments = [s.strip() for s in re.split(r"[;；\n]", evidence) if s.strip()]
    if not segments:
        return ""
    for item in company_corpus or []:
        text = _corpus_text(item)
        name = _corpus_name(item)
        for seg in segments:
            key = seg[:20]
            if (key and key in text) or (text and text in seg) or (name and name in seg):
                return name
    return ""


def verify_citation(
    result: dict,
    tender_text: str,
    company_corpus: list,
    tender_pages: list | None = None,
    file_id: int | None = None,
) -> dict:
    """双侧引用校验（PRD F6）：招标侧原文回查（按要求所属文件定位页码）+ 企业侧材料定位。"""
    quote_key = (result.get("tender_quote") or "").strip()[:20]
    page_no = None
    target_file = file_id if file_id is not None else result.get("file_id")
    pages = tender_pages or []
    if target_file is not None:
        # 原文回查与页码定位都限定在要求所属文件内，避免附件同文句“借用”其他文件的引用
        pages = [p for p in pages if p.get("file_id") == target_file]
        scoped_text = "\n".join(p.get("content") or "" for p in pages)
        tender_ok = bool(quote_key) and bool(scoped_text) and quote_key in scoped_text
    else:
        tender_ok = bool(quote_key) and quote_key in (tender_text or "")
    if tender_ok:
        for page in pages:
            if quote_key in (page.get("content") or ""):
                page_no = page.get("page_no")
                break

    evidence = (result.get("company_evidence") or "").strip()
    company_status = "n/a"
    material = ""
    if not evidence:
        company_status = "n/a" if result.get("verdict") in ("fail", "insufficient") else "missing"
    else:
        material = _locate_company_material(evidence, company_corpus)
        company_status = "ok" if material else "missing"

    warnings = []
    if not tender_ok:
        warnings.append("⚠招标原文引用未回查到")
    if company_status == "missing":
        warnings.append("⚠企业证据未定位到材料")
    if warnings:
        result["reason"] = f"{result.get('reason', '')}（{'，'.join(warnings)}）"
    result["verify"] = {"tender": "ok" if tender_ok else "missing", "company": company_status}
    result["tender_page"] = page_no
    result["company_material"] = material
    return result


# ---------- 法规引用 ----------
# 类别关键词与 REQUIREMENT_CATEGORIES 枚举一一对应，避免出现枚举外的类别
LAW_CATEGORY_KEYWORDS = {
    "qualification": ["资格", "资质", "许可证"],
    "performance": ["业绩", "履约", "类似项目"],
    "finance": ["财务", "保证金", "资金"],
    "tech": ["技术", "参数", "标准"],
    "formal": ["投标文件", "签章", "密封", "份数"],
    "score": ["评标", "评分", "中标", "报价"],
}
assert set(LAW_CATEGORY_KEYWORDS) == set(REQUIREMENT_CATEGORIES)

_LAW_RAG_CACHE: dict[str, str] = {}
_LAW_CACHE_MAX = 512


def clear_law_cache() -> None:
    """法规库变更后清空检索缓存。"""
    _LAW_RAG_CACHE.clear()


def _rag_law_text(category: str, content: str) -> str:
    """法规库语义检索（失败或无命中返回空串，回退关键词匹配）。"""
    normalized = re.sub(r"\s+", "", content or "")
    key = f"{category}|{normalized[:80]}|{len(normalized)}"
    if key in _LAW_RAG_CACHE:
        return _LAW_RAG_CACHE[key]
    text = ""
    try:
        from app.rag import query as rag_query

        hits = rag_query("law", content or category, n=1, min_similarity=0.25)
        if hits:
            hit = hits[0]
            meta = hit.get("metadata") or {}
            name = str(meta.get("law_name") or "").strip()
            article = str(meta.get("article_no") or "").strip()
            body = str(hit.get("document") or "").strip()
            if body:
                text = f"{name}{article}：{body[:120]}"
    except Exception:  # noqa: BLE001 RAG 不可用时静默回退
        text = ""
    if len(_LAW_RAG_CACHE) >= _LAW_CACHE_MAX:
        _LAW_RAG_CACHE.clear()
    _LAW_RAG_CACHE[key] = text
    return text


def match_law_keyword(laws: list[dict], category: str, content: str) -> str:
    """按类别关键词 + 内容词为要求匹配最相关法规（确定性，无 RAG 依赖）。"""
    if not laws:
        return ""
    words = list(LAW_CATEGORY_KEYWORDS.get(category, []))
    words += [w for w in re.findall(r"[\u4e00-\u9fa5]{2,6}", content or "")[:8] if w not in words]
    best, best_score = None, 0
    for law in laws:
        text = f"{law.get('law_name', '')}{law.get('content', '')}"
        score = sum(1 for word in words if word in text)
        if score > best_score:
            best, best_score = law, score
    if best is None:
        return ""
    return f"{best.get('law_name', '')}{best.get('article_no', '')}：{str(best.get('content', ''))[:120]}"


def select_law_text(laws: list[dict], category: str, content: str) -> str:
    """为单条要求匹配最相关法规：优先法规 RAG 检索，失败回退关键词打分。"""
    rag_text = _rag_law_text(category, content)
    if rag_text:
        return rag_text
    return match_law_keyword(laws, category, content)


def pick_law(db, category: str, content: str) -> str:
    from app.models.bidding import LawDoc

    laws = [
        {"law_name": law.law_name, "article_no": law.article_no, "content": law.content}
        for law in db.query(LawDoc).all()
    ]
    return select_law_text(laws, category, content)
