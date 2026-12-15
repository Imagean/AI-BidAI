"""符合性自查领域服务：单条判定、LLM 批量判定、企业资质匹配与法规引用。

从 app.api.bidding 拆出，供 HTTP 路由与 LangGraph 流水线共用（避免流水线反向依赖 API 层）。
"""
import re
from datetime import date, datetime, timedelta

from app.core import llm
from app.core.config import get_settings
from app.core.llm import parse_llm_array
from app.models.bidding import CompanyCert, CompanyPerformance, PrecheckItem

settings = get_settings()

CERT_LEVELS = ("特级", "一级", "二级", "三级", "甲级", "乙级")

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


def _parse_date_value(value) -> date | None:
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
    cutoff = (as_of or date.today()) - timedelta(days=365 * years)
    out = []
    for perf in performances:
        signed = _parse_date_value(_attr(perf, "sign_date"))
        if signed is None or signed >= cutoff:
            out.append(perf)
    return out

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


def _attr(obj, name, default=""):
    """兼容 ORM 对象与 dict/Proxy。"""
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _match_cert(req_content: str, certs: list[CompanyCert], as_of: date | None = None) -> CompanyCert | None:
    """资质要求与企业证书做包含匹配：优先等级词命中，其次泛“资质/证书”命中；过期证书不参与匹配。"""
    levels = [lv for lv in CERT_LEVELS if lv in req_content]
    today = as_of or date.today()
    for cert in certs:
        valid_until = _attr(cert, "valid_until")
        if isinstance(valid_until, str):
            # LangGraph state 中的证书是可序列化 dict，日期为 ISO 字符串
            try:
                valid_until = date.fromisoformat(valid_until[:10]) if valid_until else None
            except ValueError:
                valid_until = None
        if valid_until and valid_until < today:
            continue
        name = _attr(cert, "cert_name") or ""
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


def _judge_requirement(
    req,
    certs: list[CompanyCert],
    performances: list[CompanyPerformance],
    db=None,
    precheck_names: set[str] | None = None,
    as_of: date | None = None,
) -> tuple[str, str, str, str]:
    """单条要求判定，返回 (verdict, judge_path, reason, company_evidence)。"""
    category = req.category
    threshold = int(req.judge_value) if (req.judge_value or "").isdigit() else 0
    cutoff = _resolve_as_of(req, db, as_of)

    if req.judge_type == "numeric":
        if threshold <= 0:
            return "insufficient", "calc", "要求中的数值阈值无法解析，请人工判定", ""
        if category == "performance":
            valid = valid_performances(performances, req.content, cutoff)
            count = len(valid)
            period = parse_period_years(req.content)
            scope = f"近{period}年" if period else ""
            evidence = f"企业{scope}有效业绩共 {count} 条（要求不少于 {threshold} 个）"
            if count >= threshold:
                return "pass", "calc", f"{scope}业绩数量 {count} 满足不少于 {threshold} 的要求", evidence
            if count > 0:
                return "partial", "calc", f"{scope}业绩数量 {count} 不足 {threshold}，需补充业绩或争取澄清", evidence
            return "fail", "calc", f"企业{scope}无有效业绩，无法满足业绩数量要求", evidence
        if category == "qualification":
            cert = _match_cert(req.content, certs, cutoff)
            if cert:
                return "pass", "calc", "资质证书匹配", _attr(cert, "cert_name")
            return "insufficient", "calc", "资质数量要求暂无法自动比对，请人工判定", ""
        return "insufficient", "calc", f"{category} 类数值要求暂无自动比对资料，请人工判定", ""

    if category == "qualification":
        if not certs:
            return "insufficient", "calc", "企业资质库为空，请先录入资质证书", ""
        cert = _match_cert(req.content, certs, cutoff)
        if cert:
            return "pass", "calc", "资质证书匹配", _attr(cert, "cert_name")
        return "fail", "calc", "资质库中未找到匹配等级/名称的证书", "; ".join(str(_attr(c, "cert_name")) for c in certs[:5])

    if category == "performance":
        if not performances:
            return "insufficient", "rag", "企业业绩库为空，请先录入业绩", ""
        valid = valid_performances(performances, req.content, cutoff)
        pool = valid or performances
        hit = [
            _attr(p, "project_name")
            for p in pool
            if any(w and w in str(_attr(p, "project_name")) for w in re.findall(r"[\u4e00-\u9fa5]{2,6}", req.content))
        ]
        evidence = "; ".join(hit[:3]) if hit else "; ".join(str(_attr(p, "project_name")) for p in pool[:3])
        if not valid and parse_period_years(req.content):
            return "fail", "calc", "企业无满足时效要求的业绩", ""
        return "pass", "calc", "存在可对应的企业业绩", evidence

    if category == "formal":
        name = formal_precheck_name(req.content)
        exists = (
            db.query(PrecheckItem)
            .filter(PrecheckItem.project_id == req.project_id, PrecheckItem.item_name == name)
            .first()
            if db is not None
            else name in (precheck_names or set())
        )
        if not exists and db is not None:
            db.add(PrecheckItem(project_id=req.project_id, item_name=name, auto_check=True, auto_result="unknown"))
            db.commit()
        # 无论预检项是否已存在，形式要求均需人工在废标清单核对
        reason = (
            "形式要求已在废标清单中，请人工核对"
            if exists
            else "形式要求已生成废标检查项，请在废标清单中人工核对"
        )
        return "insufficient", "rag", reason, ""

    # RAG 路径：企业材料向量库语义检索（tech 等无精确规则可走的类别）
    from app.rag import query as rag_query

    hits = rag_query("company", req.content, n=3, min_similarity=0.35)
    if hits:
        names = "；".join(f"{h['metadata'].get('kind', '材料')}：{h['document'][:40]}" for h in hits[:2])
        return "partial", "rag", f"企业资料库语义匹配到相关材料（相似度 {hits[0]['similarity']:.2f}），建议人工确认", names
    return "insufficient", "rag", "暂无自动判定规则，且企业资料库未匹配到相关材料，需人工或 LLM 辅助判定", ""


def _llm_check_verdicts(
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
        f"- {_attr(c, 'cert_name')}（{_attr(c, 'cert_level')}，有效期至{_attr(c, 'valid_until') or '未知'}）" for c in certs
    ] or ["-（空）"]
    perf_lines = [
        f"- {_attr(p, 'project_name')}（合同额{_attr(p, 'contract_amount') or '未知'}，签订{_attr(p, 'sign_date') or '未知'}，"
        f"{'已验收' if _attr(p, 'acceptance') else '未验收'}）"
        for p in performances
    ] or ["-（空）"]
    staff_lines = [
        f"- {_attr(s, 'staff_name')}：{_attr(s, 'cert_name')}（证书号 {_attr(s, 'cert_no') or '未知'}，"
        f"有效期至{_attr(s, 'valid_until') or '未知'}）"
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
    req_lines = [f"{i+1}. {r.content[:120]}" for i, r in enumerate(requirements)]
    prompt = (
        f"{CHECK_PROMPT}\n\n【企业资料-资质证书】\n" + "\n".join(cert_lines)
        + "\n【企业资料-人员证书】\n" + "\n".join(staff_lines)
        + "\n【企业资料-基本信息/财务】\n" + ("\n".join(profile_lines) if profile_lines else "-（空）")
        + "\n【企业资料-业绩】\n" + "\n".join(perf_lines)
        + "\n【投标要求】\n" + "\n".join(req_lines)
    )
    raw = llm.llm_chat(prompt, timeout=180.0, scene="judge", meta=meta)
    arr = parse_llm_array(raw)
    if not arr:
        return {}
    valid_verdicts = {"pass", "partial", "fail", "insufficient"}
    out: dict[int, dict] = {}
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


def verify_citation(result: dict, tender_text: str, company_corpus: list[str]) -> dict:
    """双侧引用校验（PRD F6）：招标侧原文回查 + 企业侧材料定位。"""
    quote_key = (result.get("tender_quote") or "").strip()[:20]
    tender_ok = bool(quote_key) and quote_key in (tender_text or "")

    evidence = (result.get("company_evidence") or "").strip()
    if not evidence:
        company_status = "n/a" if result.get("verdict") in ("fail", "insufficient") else "missing"
    else:
        ev_key = evidence[:20]
        company_status = (
            "ok" if any(ev_key in c or (c and c in evidence) for c in company_corpus) else "missing"
        )

    warnings = []
    if not tender_ok:
        warnings.append("⚠招标原文引用未回查到")
    if company_status == "missing":
        warnings.append("⚠企业证据未定位到材料")
    if warnings:
        result["reason"] = f"{result.get('reason', '')}（{'，'.join(warnings)}）"
    result["verify"] = {"tender": "ok" if tender_ok else "missing", "company": company_status}
    return result


# ---------- 法规引用 ----------
LAW_CATEGORY_KEYWORDS = {
    "qualification": ["资格", "资质", "许可证"],
    "performance": ["业绩", "履约", "类似项目"],
    "finance": ["财务", "保证金", "资金"],
    "formal": ["投标文件", "签章", "密封", "份数"],
    "tech": ["技术", "参数", "标准"],
    "service": ["服务", "售后", "响应"],
    "price": ["报价", "价格", "最高限价"],
    "score": ["评标", "评分", "中标", "报价"],
}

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


def _select_law_text(laws: list[dict], category: str, content: str) -> str:
    """为单条要求匹配最相关法规：优先法规 RAG 检索，失败回退关键词打分。"""
    rag_text = _rag_law_text(category, content)
    if rag_text:
        return rag_text
    return match_law_keyword(laws, category, content)


def _pick_law(db, category: str, content: str) -> str:
    from app.models.bidding import LawDoc

    laws = [
        {"law_name": law.law_name, "article_no": law.article_no, "content": law.content}
        for law in db.query(LawDoc).all()
    ]
    return _select_law_text(laws, category, content)
