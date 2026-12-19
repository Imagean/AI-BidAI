"""项目元信息抽取与回填：从公告摘要/招标文件正文提取招标编号、预算、递交截止、招标人。

仅在项目对应字段为空时回填，不覆盖用户手工录入值。
"""
import re
from datetime import date

_NO_RE = re.compile(
    r"(?:采购项目编号|项目编号|招标编号|采购编号|招标项目编号|项目代码)\s*[:：]\s*"
    r"([A-Za-z0-9][A-Za-z0-9\-_/（）()【】\[\]]{2,49})"
)
_BUDGET_RE = re.compile(
    r"(?:采购预算|预算金额|项目预算|最高限价|招标控制价|预算)\s*(?:[（(][^）)]{0,12}[）)])?\s*[:：]?\s*"
    r"(?:人民币)?\s*([0-9][0-9,，]*(?:\.[0-9]+)?\s*(?:万元|元|万))"
)
_TENDERER_RE = re.compile(
    r"(?:采购人|招标人|采购单位|建设单位)\s*[:：]\s*([^\s\\\r\n|，,；;（(：:]{2,40})"
)
_DEADLINE_PATTERNS = (
    r"(?:投标|响应|申请|报价|磋商|谈判)?(?:文件)?(?:递交|提交|接收)?截止时间[^0-9]{0,12}"
    r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日",
    r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日(?:\s*\d{1,2}\s*[时:：]\s*\d{0,2}\s*分?)?"
    r"[^。；\n]{0,16}?(?:前)?(?:递交|提交)(?:投标|响应)?文件",
    r"于\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日[^。；\n]{0,30}?前(?:递交|提交)",
    r"(?:投标|响应|递交|提交)?截止(?:时间|日期)?\s*[:：]?\s*(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})",
    r"于\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日",
)


def _safe_date(y: str, m: str, d: str) -> date | None:
    try:
        parsed = date(int(y), int(m), int(d))
    except (TypeError, ValueError):
        return None
    return parsed if 2000 <= parsed.year <= 2100 else None


def extract_project_meta(text: str | None) -> dict:
    """从文本中抽取项目元信息，返回可能包含 tender_no/budget/submit_deadline/tenderer 的字典。"""
    content = text or ""
    meta: dict[str, str] = {}
    m = _NO_RE.search(content)
    if m:
        meta["tender_no"] = m.group(1).strip()
    m = _BUDGET_RE.search(content)
    if m:
        meta["budget"] = re.sub(r"\s+", "", m.group(1)).replace("，", ",")
    m = _TENDERER_RE.search(content)
    if m:
        meta["tenderer"] = m.group(1).strip()
    for pattern in _DEADLINE_PATTERNS:
        m = re.search(pattern, content)
        if not m:
            continue
        parsed = _safe_date(m.group(1), m.group(2), m.group(3))
        if parsed is not None:
            meta["submit_deadline"] = parsed.isoformat()
            break
    return meta


def apply_project_meta(db, project, text: str | None) -> bool:
    """将抽取到的元信息仅回填到项目空字段，返回是否有变更（不提交事务）。"""
    if project is None:
        return False
    meta = extract_project_meta(text)
    changed = False
    if meta.get("tender_no") and not (project.tender_no or "").strip():
        project.tender_no = meta["tender_no"][:128]
        changed = True
    if meta.get("budget") and not (project.budget or "").strip():
        project.budget = meta["budget"][:64]
        changed = True
    if meta.get("tenderer") and not (project.tenderer or "").strip():
        project.tenderer = meta["tenderer"][:255]
        changed = True
    if meta.get("submit_deadline") and project.submit_deadline is None:
        parsed = _safe_date(*meta["submit_deadline"].split("-"))
        if parsed is not None:
            project.submit_deadline = parsed
            changed = True
    return changed


def fill_project_meta_from_sources(db, project) -> bool:
    """从项目招标文件切片与来源公告摘要回填项目缺失元信息（不提交事务）。"""
    if project is None:
        return False
    from app.models.bidding import TenderChunk
    from app.models.tender import Announcement, Opportunity, TenderFile

    changed = False
    file_ids = [
        r[0]
        for r in db.query(TenderFile.id)
        .filter(TenderFile.project_id == project.id, TenderFile.file_type == "tender_doc")
        .all()
    ]
    if file_ids:
        lines = [
            r[0]
            for r in db.query(TenderChunk.content)
            .filter(TenderChunk.file_id.in_(file_ids))
            .order_by(TenderChunk.id)
            .all()
        ]
        changed |= apply_project_meta(db, project, "\n".join(lines))
    ann = None
    opp = db.query(Opportunity).filter(Opportunity.project_id == project.id).first()
    if opp is not None:
        ann = db.get(Announcement, opp.announcement_id)
    if ann is None:
        ann = db.query(Announcement).filter(Announcement.title == project.name).first()
    if ann is not None:
        changed |= apply_project_meta(db, project, f"{ann.title}\n{ann.summary or ''}")
    return changed
