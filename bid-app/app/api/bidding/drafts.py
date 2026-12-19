"""标书草稿组装、签发与导出路由。"""

import io
import json
import re
from urllib.parse import quote

from fastapi import Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.api.bidding._shared import new_router
from app.services.project_access import get_project
from app.core.compliance import COMPLIANCE_DISCLAIMER
from app.core.deps import get_current_user
from app.core.ownership import parse_owner_id
from app.db.session import get_db
from app.models.bidding import (
    BidDocVersion,
    BidDraft,
    CompanyCert,
    CompanyProfile,
    CompanyStaffCert,
    RequirementItem,
    TenderChunk,
)
from app.models.tender import TenderFile, TenderProject
from app.models.user import User
from app.schemas.common import ApiResponse
from app.services.drafts import drafts_generate_service

router = new_router()

DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class DraftGenerateIn(BaseModel):
    new_version: bool = False
    # auto=跟随场景路由 / api=云端模型 / finetune=本地微调文风模型 / template=仅模板
    model: str = Field(default="auto", pattern="^(auto|api|finetune|template)$")


@router.post("/projects/{pid}/drafts/generate", response_model=ApiResponse)
def drafts_generate(
    pid: int,
    body: DraftGenerateIn | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    get_project(db, pid, user)  # 归属校验：禁止为他人项目生成草稿（触发 LLM + 落库）
    data = drafts_generate_service(
        pid,
        bool(body and body.new_version),
        body.model if body else "auto",
        user,
        db,
    )
    return ApiResponse(data=data)


def _draft_rows(db: Session, pid: int, version: int | None = None) -> list[BidDraft]:
    query = db.query(BidDraft).filter(BidDraft.project_id == pid)
    if version is not None:
        query = query.filter(BidDraft.version == version)
    return query.order_by(BidDraft.id).all()


def _requirement_map(db: Session, drafts: list[BidDraft]) -> dict[int, RequirementItem]:
    req_ids = {d.requirement_id for d in drafts if d.requirement_id}
    if not req_ids:
        return {}
    return {r.id: r for r in db.query(RequirementItem).filter(RequirementItem.id.in_(req_ids)).all()}


def _drafts_payload(db: Session, drafts: list[BidDraft]) -> list[dict]:
    reqs = _requirement_map(db, drafts)
    return [
        {
            "id": d.id,
            "requirement_id": d.requirement_id,
            "item_no": reqs[d.requirement_id].item_no if d.requirement_id in reqs else "",
            "requirement": reqs[d.requirement_id].content if d.requirement_id in reqs else "",
            "content": d.content,
            "version": d.version,
            "source": d.source,
            "model_name": d.model_name,
            "created_at": d.created_at.isoformat() if d.created_at else None,
        }
        for d in drafts
    ]


@router.get("/projects/{pid}/drafts", response_model=ApiResponse)
def drafts_list(
    pid: int,
    version: int | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    get_project(db, pid, user)
    return ApiResponse(data=_drafts_payload(db, _draft_rows(db, pid, version)))


@router.get("/projects/{pid}/drafts/versions", response_model=ApiResponse)
def drafts_versions(pid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """草稿版本列表：每版条目数、来源分布与生成时间。"""
    get_project(db, pid, user)
    groups: dict[int, dict] = {}
    for d in _draft_rows(db, pid):
        group = groups.setdefault(
            d.version,
            {"version": d.version, "count": 0, "sources": {}, "created_at": d.created_at},
        )
        group["count"] += 1
        group["sources"][d.source] = group["sources"].get(d.source, 0) + 1
        if d.created_at and (group["created_at"] is None or d.created_at < group["created_at"]):
            group["created_at"] = d.created_at
    data = [
        {
            **group,
            "created_at": group["created_at"].isoformat() if group["created_at"] else None,
        }
        for group in sorted(groups.values(), key=lambda g: -g["version"])
    ]
    return ApiResponse(data=data)


@router.get("/projects/{pid}/drafts/compare", response_model=ApiResponse)
def drafts_compare(
    pid: int,
    left: int,
    right: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """草稿版本对比：按要求维度标记新增/删除/修改/未变。"""
    get_project(db, pid, user)
    left_rows = _draft_rows(db, pid, left)
    right_rows = _draft_rows(db, pid, right)
    if not left_rows or not right_rows:
        raise HTTPException(status_code=404, detail=f"草稿版本 v{left} 或 v{right} 不存在")

    def key(d: BidDraft):
        return d.requirement_id if d.requirement_id is not None else f"draft-{d.id}"

    left_map = {key(d): d for d in left_rows}
    right_map = {key(d): d for d in right_rows}
    reqs = _requirement_map(db, left_rows + right_rows)
    summary = {"added": 0, "removed": 0, "changed": 0, "same": 0}
    items = []
    for req_key in sorted(set(left_map) | set(right_map), key=str):
        old, new = left_map.get(req_key), right_map.get(req_key)
        if old and not new:
            status = "removed"
        elif new and not old:
            status = "added"
        elif (old.content or "").strip() != (new.content or "").strip():
            status = "changed"
        else:
            status = "same"
        summary[status] += 1
        req_id = old.requirement_id if old else new.requirement_id
        req = reqs.get(req_id) if req_id else None
        items.append(
            {
                "requirement_id": req_id,
                "item_no": req.item_no if req else "",
                "requirement": req.content if req else "",
                "status": status,
                "left_content": old.content if old else "",
                "right_content": new.content if new else "",
            }
        )
    return ApiResponse(data={"left": left, "right": right, "summary": summary, "items": items})


FORMAT_HEADING_RE = re.compile(r"^格式[一二三四五六七八九十百\d]+[：:]\s*(.*)$")
FORMAT_TOC_RE = re.compile(r"^[一二三四五六七八九十]+[、.．]\s*(.+)$")
_FORMAT_NOISE_PREFIX = ("（以下", "(以下", "附件", "注：", "注:", "说明：", "说明:")

_CATEGORY_CHAPTER_HINTS = {
    "tech": ("技术", "方案", "服务", "质量", "实施", "售后", "响应表"),
    "performance": ("业绩", "商务", "资格", "证明", "响应"),
    "qualification": ("资格", "资质", "证明", "声明", "授权", "营业执照", "承诺", "封面"),
    "finance": ("财务", "承诺", "商务", "报价", "声明", "证明"),
    "formal": ("承诺", "响应", "投标函", "证明", "授权", "声明", "封面", "目录"),
    "score": ("报价", "开标", "分项", "一览表", "技术", "商务"),
}

# ============ 交付质量闸门（可交付标书） ============
# 结构化待填框：需投标人填写的商业/决策要素，AI 绝不编造；不算"占位符污染"，但列入人工待办。
TODO_FIELD_RE = re.compile(r"【待填[:：]([^】]+)】")
# 含糊占位符污染：AI 生成时把"见证书/详见附件/按格式编制"等空话当成正文，必须硬拦截。
VAGUE_PLACEHOLDER_RE = re.compile(
    r"见证书|详见附件|详见报价文件|按招标文件格式要求编制|详见技术标|详见商务偏离表|待定|XXX|xxx"
)
# AI 声明泄露：正文里出现"AI 辅助生成/免责声明/本报告由 AI"等元信息，必须硬拦截。
AI_DISCLOSURE_RE = re.compile(r"AI\s*辅助生成|免责声明|本报告.{0,6}AI|由\s*AI\s*生成")

# 行业关键词：用于资质/人员证书与项目行业的弱匹配，避免建筑资质串进 IT 项目。
_INDUSTRY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "it": ("软件", "信息", "计算机", "网络", "数据", "智慧", "数字化", "系统集成", "运维", "开发"),
    "construction": ("建筑", "施工", "市政", "装饰", "土建", "公路", "水利", "工程总承包", "监理", "造价", "建造师", "安全工程师"),
}


def _industry_group(text: str | None) -> str:
    """按文本猜测行业分组；无法判断或混合时返回空串（不误删证书）。"""
    content = (text or "").lower()
    hits = {g for g, words in _INDUSTRY_KEYWORDS.items() if any(w in content for w in words)}
    return next(iter(hits)) if len(hits) == 1 else ""


def _todo(field: str) -> str:
    """构造结构化待填框，如 【待填:投标报价】。"""
    return f"【待填:{field}】"


def _dedupe_paragraphs(paragraphs: list[str]) -> list[str]:
    """段落级去重：保留首次出现，剔除 R002-R122 式复读（去除首尾空白后比较）。"""
    seen: set[str] = set()
    result: list[str] = []
    for raw in paragraphs:
        text = str(raw)
        key = re.sub(r"\s+", "", text)
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(text)
    return result


def _project_industry_text(project: "TenderProject") -> str:
    return " ".join(
        str(getattr(project, attr, "") or "") for attr in ("industry", "name", "region", "remark")
    )


def _readiness(project: "TenderProject", sections: list[dict]) -> dict:
    """交付闸门：扫描组装后的章节，区分"阻断项(AI 污染)"与"人工待办(需企业填写)"。

    - blocking：空章、含糊占位符、AI 声明泄露、重复段落 —— AI 能控制却没做好，硬拦截。
    - manual_todo：结构化待填框 —— 报价/工期/授权代表等决策要素，人工填写，不拦截。
    """
    blocking: list[dict] = []
    manual: list[dict] = []
    for sec in sections:
        title = sec.get("title", "")
        paras = [str(p) for p in (sec.get("paragraphs") or [])]
        # 空章 = 段落列表为空或全空白；结构化待填框属合法占位（人工待办），不算空章。
        meaningful = [p for p in paras if p.strip()]
        if not meaningful:
            blocking.append({"code": "EMPTY_SECTION", "section": title, "message": f"第{title}章无任何内容"})
        seen: set[str] = set()
        for p in paras:
            key = re.sub(r"\s+", "", p)
            if key and key in seen:
                blocking.append({"code": "DUPLICATE", "section": title, "message": f"第{title}章存在重复段落"})
                break
            seen.add(key)
            if VAGUE_PLACEHOLDER_RE.search(p):
                blocking.append({"code": "VAGUE_PLACEHOLDER", "section": title, "message": f"第{title}章含含糊占位符：{p[:40]}"})
            if AI_DISCLOSURE_RE.search(p):
                blocking.append({"code": "AI_DISCLOSURE", "section": title, "message": f"第{title}章含 AI 声明/免责声明"})
        for field in TODO_FIELD_RE.findall("\n".join(paras)):
            manual.append({"code": "TODO", "section": title, "field": field, "message": f"第{title}章待填写：{field}"})
    # 同章多段命中只报一次，避免刷屏
    blocking = list({(b["code"], b["section"], b["message"]): b for b in blocking}.values())
    manual = list({(m["section"], m["field"]): m for m in manual}.values())
    return {
        "ready": not blocking,
        "blocking": blocking,
        "manual_todo": manual,
        "blocking_count": len(blocking),
        "manual_todo_count": len(manual),
    }


def _clean_format_title(title: str) -> str:
    text = re.sub(r"^[《【（(\s]+|[》】）)\s]+$", "", (title or "").strip())
    text = re.sub(r"[（(]如适用[）)]", "", text)
    return text.strip(" ：:、.。")[:60]


def _extract_format_chapters(db: Session, project_id: int) -> list[str]:
    """从招标文件「投标文件格式」章节解析格式清单标题（PRD F11）。"""
    file_ids = [f.id for f in db.query(TenderFile).filter(TenderFile.project_id == project_id).all()]
    if not file_ids:
        return []
    chunks = (
        db.query(TenderChunk)
        .filter(TenderChunk.file_id.in_(file_ids))
        .order_by(TenderChunk.id)
        .all()
    )
    lines: list[str] = []
    for chunk in chunks:
        chapter = chunk.chapter or ""
        if "格式" not in chapter or "评标" in chapter:
            continue
        lines.extend(line.strip() for line in (chunk.content or "").splitlines() if line.strip())
    if not lines:
        return []
    titles: list[str] = []
    index = 0
    while index < len(lines):
        match = FORMAT_HEADING_RE.match(lines[index])
        if match:
            title = match.group(1).strip()
            cursor = index + 1
            while not title and cursor < len(lines):
                candidate = lines[cursor].strip()
                cursor += 1
                if candidate.startswith(_FORMAT_NOISE_PREFIX):
                    continue
                if "，" in candidate or candidate.endswith("。"):
                    continue
                if len(candidate) <= 40 and not re.match(r"^(致|日期|编号|投标人|供应商|年\s*月)", candidate):
                    title = candidate
                    break
            clean = _clean_format_title(title)
            if len(clean) >= 2 and clean not in titles and not clean.startswith("以下"):
                titles.append(clean)
            index = cursor if cursor > index else index + 1
            continue
        index += 1
    if len(titles) < 2:
        # 退化：部分文件目录页直接列出「一、投标函」等
        toc: list[str] = []
        started = False
        for line in lines:
            if line.endswith("投标文件目录"):
                started = True
                continue
            if not started:
                continue
            match = FORMAT_TOC_RE.match(line)
            if match:
                clean = _clean_format_title(match.group(1))
                if len(clean) >= 2 and clean not in toc:
                    toc.append(clean)
            elif toc and len(line) > 30:
                break
        if len(toc) >= 2:
            titles = toc
    return titles[:40]


def _bidder_profile(db: Session) -> "CompanyProfile | None":
    """投标人企业档案（单行覆盖式）；用于投标函自动填入真实身份字段。"""
    return db.query(CompanyProfile).order_by(CompanyProfile.id).first()


def _bid_letter_paragraphs(project: TenderProject, profile: "CompanyProfile | None") -> list[str]:
    """投标函：真实字段自动填入，商业/决策要素留结构化待填框，绝不编造。"""
    bidder = (profile.company_name if profile and profile.company_name else "") or _todo("投标人全称")
    credit = (profile.credit_code if profile and profile.credit_code else "") or _todo("统一社会信用代码")
    legal = (profile.legal_person if profile and profile.legal_person else "") or _todo("法定代表人")
    tender_no = (project.tender_no or "").strip() or _todo("招标编号")
    tenderer = (project.tenderer or "").strip() or _todo("招标人名称")
    return [
        f"致：{tenderer}",
        f"我方 {bidder}（统一社会信用代码：{credit}，法定代表人：{legal}）已仔细研读《{project.name}》"
        f"（招标编号：{tender_no}）招标文件全部内容，自愿参加本项目投标，并完全接受招标文件的各项要求。",
        f"1. 投标总报价：人民币大写 {_todo('投标报价大写')}，小写 {_todo('投标报价小写')}（大小写须一致，以大写为准）；"
        f"2. 工期/服务期：{_todo('工期或服务期')}；3. 投标有效期：{_todo('投标有效期')}。",
        f"4. 项目负责人：{_todo('项目负责人')}；授权代表：{_todo('授权代表')}。"
        f"5. 我方承诺：所提交材料真实有效，完全响应招标文件实质性要求，并按合同约定履行全部义务。",
        f"投标人（盖章）：{_todo('投标人公章')}    法定代表人或授权代表（签字）：{_todo('授权代表签字')}",
        f"签署日期：{_todo('签署日期（年月日）')}",
    ]


def _quote_paragraphs(project: TenderProject, profile: "CompanyProfile | None") -> list[str]:
    """报价文件/开标一览表：结构化待填框，不写"详见报价文件"空话。"""
    bidder = (profile.company_name if profile and profile.company_name else "") or _todo("投标人全称")
    tender_no = (project.tender_no or "").strip() or _todo("招标编号")
    return [
        f"项目名称：{project.name}；招标编号：{tender_no}；投标人：{bidder}。",
        f"投标总报价（大写）：{_todo('投标报价大写')}；（小写）：{_todo('投标报价小写')}（大小写须一致，以大写为准）。",
        f"工期/服务期：{_todo('工期或服务期')}；报价有效期：{_todo('投标有效期')}。",
        f"分项报价明细请附本表之后；报价大小写金额不一致时以大写金额为准。",
        "开标一览表（盖章签字）：",
        f"投标人（盖章）：{_todo('投标人公章')}    授权代表（签字）：{_todo('授权代表签字')}",
    ]


def _certificate_lines(
    project: TenderProject, certs: list, staff_certs: list
) -> list[str]:
    """证书清单：只列真实字段，缺等级/有效期留待填框；按项目行业弱匹配过滤错配证书。"""
    project_group = _industry_group(_project_industry_text(project))
    lines: list[str] = []
    for c in certs:
        if project_group:
            cert_group = _industry_group(f"{c.cert_name} {getattr(c, 'remark', '') or ''}")
            if cert_group and cert_group != project_group:
                continue  # 明确跨行业（如建筑证书进 IT 项目）才剔除；无法判断的保留，避免误删
        level = (c.cert_level or "").strip() or _todo("证书等级")
        valid = c.valid_until.isoformat() if c.valid_until else _todo("有效期")
        lines.append(f"{c.cert_name}（等级：{level}，有效期至：{valid}）")
    for s in staff_certs:
        if project_group:
            person_group = _industry_group(f"{s.cert_name} {getattr(s, 'remark', '') or ''}")
            if person_group and person_group != project_group:
                continue
        valid = s.valid_until.isoformat() if s.valid_until else _todo("有效期")
        lines.append(f"人员证书：{s.staff_name} {s.cert_name}（有效期至：{valid}）")
    return lines


def _assemble_sections(project: TenderProject, drafts: list[BidDraft], db: Session) -> list[dict]:
    """按招标文件「投标文件格式」章节组装；未解析到格式章节时回退常用五章格式。

    证书只取本项目归属人的：签字标书会固化进 sections_json 并导出给招标人，
    全表拉取会把其他租户的资质证书烘焙进标书（跨租户内容泄露）。
    """
    project_owner = parse_owner_id(getattr(project, "owner_id", None))
    cert_query = db.query(CompanyCert)
    staff_query = db.query(CompanyStaffCert)
    # 归属项目仅取本人证书；无主项目（仅管理员可达）仅取历史 NULL 共享数据，绝不跨租户泄漏
    cert_query = cert_query.filter(CompanyCert.owner_id == project_owner)
    staff_query = staff_query.filter(CompanyStaffCert.owner_id == project_owner)
    certs = cert_query.all()
    staff_certs = staff_query.all()
    reqs = _requirement_map(db, drafts)
    profile = _bidder_profile(db)
    cert_lines = _certificate_lines(project, certs, staff_certs)

    format_titles = _extract_format_chapters(db, project.id)
    if format_titles:
        sections = [{"no": idx, "title": title, "paragraphs": []} for idx, title in enumerate(format_titles, 1)]
        for d in drafts:
            req = reqs.get(d.requirement_id) if d.requirement_id else None
            prefix = f"{req.item_no} " if req else ""
            paragraph = f"{prefix}{d.content}"
            category = req.category if req else "tech"
            hints = _CATEGORY_CHAPTER_HINTS.get(category, _CATEGORY_CHAPTER_HINTS["tech"])
            target = None
            for hint in hints:
                target = next((i for i, sec in enumerate(sections) if hint in sec["title"]), None)
                if target is not None:
                    break
            if target is None and req is not None:
                words = re.findall(r"[\u4e00-\u9fa5]{2,6}", req.content or "")
                best, best_score = None, 0
                for i, sec in enumerate(sections):
                    score = sum(1 for word in words[:8] if word in sec["title"])
                    if score > best_score:
                        best, best_score = i, score
                target = best
            if target is None:
                target = 0
            sections[target]["paragraphs"].append(paragraph)
        # 投标函完整正文（真实字段 + 结构化待填框），放在章节最前
        letter = next((sec for sec in sections if "投标函" in sec["title"]), None)
        if letter is not None:
            letter["paragraphs"] = _bid_letter_paragraphs(project, profile) + letter["paragraphs"]
        # 报价/开标一览表章节：结构化待填框，替换"详见报价文件"空话
        quote = next((sec for sec in sections if any(k in sec["title"] for k in ("报价", "开标一览表"))), None)
        if quote is not None:
            quote["paragraphs"] = _quote_paragraphs(project, profile) + quote["paragraphs"]
        # 资格/证明材料章节附证书清单
        if cert_lines:
            cert_sec = next(
                (sec for sec in sections if any(k in sec["title"] for k in ("资格", "证明", "资质"))),
                None,
            )
            if cert_sec is not None:
                cert_sec["paragraphs"] = cert_lines + cert_sec["paragraphs"]
        # 段落级去重 + 空章节留待填框（不再写"按格式编制"空话）
        for sec in sections:
            sec["paragraphs"] = _dedupe_paragraphs(sec["paragraphs"])
            if not sec["paragraphs"]:
                sec["paragraphs"] = [_todo(f"按招标文件格式编制：{sec['title']}")]
        return sections

    business, tech = [], []
    for d in drafts:
        req = reqs.get(d.requirement_id) if d.requirement_id else None
        prefix = f"{req.item_no} " if req else ""
        paragraph = f"{prefix}{d.content}"
        if req and req.category in ("performance", "finance", "formal", "qualification"):
            business.append(paragraph)
        else:
            tech.append(paragraph)
    sections = [
        {
            "no": 1,
            "title": "投标函",
            "paragraphs": _bid_letter_paragraphs(project, profile),
        },
        {
            "no": 2,
            "title": "资格证明文件",
            "paragraphs": _dedupe_paragraphs(cert_lines) or [_todo("资质证书、人员证书复印件（请附于本章）")],
        },
        {
            "no": 3,
            "title": "商务应答",
            "paragraphs": _dedupe_paragraphs(business) or [_todo("商务条款逐条响应（请填入或附商务偏离表）")],
        },
        {
            "no": 4,
            "title": "技术应答",
            "paragraphs": _dedupe_paragraphs(tech) or [_todo("技术应答正文（请填入或附技术标）")],
        },
        {
            "no": 5,
            "title": "报价文件",
            "paragraphs": _quote_paragraphs(project, profile),
        },
    ]
    for sec in sections:
        sec["paragraphs"] = _dedupe_paragraphs(sec["paragraphs"])
    return sections


def _paginate_sections(
    sections: list[dict], max_chars: int = 600, max_paragraphs: int = 6
) -> list[dict]:
    """按段落长度把章节切分为网页预览页（保留章节号与续页标记）。"""
    pages: list[dict] = []
    for section in sections:
        paras = [str(p) for p in (section.get("paragraphs") or [])] or [""]
        current: list[str] = []
        size = 0
        first = True
        for para in paras:
            if current and (len(current) >= max_paragraphs or size + len(para) > max_chars):
                pages.append(
                    {
                        "page_no": len(pages) + 1,
                        "section_no": section.get("no"),
                        "section_title": section.get("title", ""),
                        "title": f"第{section.get('no')}章 {section.get('title', '')}" + ("" if first else "（续）"),
                        "paragraphs": current,
                        "continued": not first,
                    }
                )
                current = []
                size = 0
                first = False
            current.append(para)
            size += len(para)
        if current:
            pages.append(
                {
                    "page_no": len(pages) + 1,
                    "section_no": section.get("no"),
                    "section_title": section.get("title", ""),
                    "title": f"第{section.get('no')}章 {section.get('title', '')}" + ("" if first else "（续）"),
                    "paragraphs": current,
                    "continued": not first,
                }
            )
    return pages


def _docx_response(
    project: TenderProject, sections: list[dict], suffix: str = "", include_disclaimer: bool = False
):
    """导出正式标书 Word。

    默认不写入任何 AI 声明/免责声明——那是产品内部合规元信息，不属于递交给招标人的标书正文；
    预览与签发响应仍通过 API 的 disclaimer 字段对外提示，满足 PRD §11 追溯要求。
    """
    from docx import Document
    from docx.enum.text import WD_BREAK
    from docx.oxml.ns import qn
    from docx.shared import Pt

    document = Document()
    # 中文正文基础排版：宋体小四、首行缩进两字符
    normal = document.styles["Normal"]
    normal.font.name = "SimSun"
    normal.font.size = Pt(12)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), "SimSun")

    document.add_heading(f"{project.name} 投标文件", level=0)
    document.add_paragraph(f"招标编号：{project.tender_no or _todo('招标编号')}    招标人：{project.tenderer or _todo('招标人名称')}")

    # 自动目录：先写目录页，正文使用“第X章”标题，便于 Word 导航与打印
    document.add_heading("目录", level=1)
    for section in sections:
        document.add_paragraph(f"第{section.get('no', '')}章  {section['title']}")
    document.add_paragraph().add_run().add_break(WD_BREAK.PAGE)

    for section in sections:
        heading = f"第{section.get('no', '')}章 {section['title']}" if section.get("no") else section["title"]
        document.add_heading(heading, level=1)
        for paragraph in section.get("paragraphs") or []:
            para = document.add_paragraph()
            para.paragraph_format.first_line_indent = Pt(24)
            para.add_run(str(paragraph))
    if include_disclaimer:
        note = document.add_paragraph(COMPLIANCE_DISCLAIMER)
        note.runs[0].font.size = Pt(9)
    buf = io.BytesIO()
    document.save(buf)
    filename = quote(f"{project.name}-投标文件{suffix}.docx")
    return StreamingResponse(
        io.BytesIO(buf.getvalue()),
        media_type=DOCX_MEDIA_TYPE,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


def _draft_model_name(drafts: list[BidDraft]) -> str:
    """生成模型标识：优先透传网关实际模型名，缺失时回退来源标签（PRD §11）。"""
    actual = sorted(
        {
            (d.model_name or "").strip()
            for d in drafts
            if (d.model_name or "").strip() and d.model_name not in ("template", "asset")
        }
    )
    if actual:
        return ",".join(actual)[:128]
    sources = {d.source for d in drafts}
    if "finetune" in sources:
        return "finetune"
    if "llm" in sources:
        return "gateway"
    if "asset" in sources:
        return "asset"
    return "template"


class BidDocSignIn(BaseModel):
    draft_version: int | None = None
    note: str = Field(default="", max_length=255)


@router.post("/projects/{pid}/bid-doc/sign", response_model=ApiResponse)
def sign_bid_doc(
    pid: int,
    body: BidDocSignIn | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """签发版本固化：将当前/指定草稿版本组装为不可变快照。"""
    project = get_project(db, pid, user)
    draft_version = body.draft_version if body else None
    drafts = _draft_rows(db, pid, draft_version)
    if not drafts:
        raise HTTPException(status_code=400, detail="暂无可签发的草稿，请先生成应答草稿")
    used_draft_version = max(d.version for d in drafts)
    sections = _assemble_sections(project, drafts, db)
    # 交付闸门：AI 污染（空章/含糊占位符/AI 声明/重复段落）硬拦截，禁止签发半成品。
    # 报价/工期等待填框属人工待办，放行签发但随响应返回清单。
    readiness = _readiness(project, sections)
    if not readiness["ready"]:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "标书存在阻断项，请先修复后再签发",
                "blocking": readiness["blocking"],
                "manual_todo": readiness["manual_todo"],
            },
        )
    model_name = _draft_model_name(drafts)
    from app.core.locks import commit_versioned, sign_lock

    note_text = (body.note if body else "") or ""
    sections_json = json.dumps(sections, ensure_ascii=False)

    def _build(version: int) -> BidDocVersion:
        return BidDocVersion(
            project_id=pid,
            version=version,
            draft_version=used_draft_version,
            status="signed",
            note=note_text,
            model_name=model_name,
            sections_json=sections_json,
            created_by=user.username,
        )

    with sign_lock():
        row, version = commit_versioned(db, BidDocVersion, pid, _build)
    write_audit(
        db, user, "create", "bid_doc_version",
        f"项目 {pid} 签发标书 v{version}（草稿 v{used_draft_version}，模型 {model_name}）",
    )
    return ApiResponse(
        data={
            "id": row.id,
            "version": version,
            "draft_version": used_draft_version,
            "model_name": model_name,
            "note": row.note,
            "created_by": row.created_by,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "section_count": len(sections),
            "disclaimer": COMPLIANCE_DISCLAIMER,
            "readiness": readiness,
        }
    )


@router.get("/projects/{pid}/bid-doc/versions", response_model=ApiResponse)
def list_bid_doc_versions(pid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    get_project(db, pid, user)
    rows = db.query(BidDocVersion).filter(BidDocVersion.project_id == pid).order_by(BidDocVersion.version.desc()).all()
    return ApiResponse(
        data=[
            {
                "id": r.id,
                "version": r.version,
                "draft_version": r.draft_version,
                "status": r.status,
                "model_name": r.model_name,
                "note": r.note,
                "created_by": r.created_by,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "section_count": len(json.loads(r.sections_json or "[]")),
            }
            for r in rows
        ]
    )


def _get_signed_doc(db: Session, pid: int, signed_version: int) -> BidDocVersion:
    row = (
        db.query(BidDocVersion)
        .filter(BidDocVersion.project_id == pid, BidDocVersion.version == signed_version)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail=f"签发版本 v{signed_version} 不存在")
    return row


@router.get("/projects/{pid}/bid-doc/preview", response_model=ApiResponse)
def preview_bid_doc(
    pid: int,
    draft_version: int | None = None,
    signed_version: int | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """网页端分页预览：按签署快照或实时草稿组装章节。"""
    project = get_project(db, pid, user)
    if signed_version is not None:
        row = _get_signed_doc(db, pid, signed_version)
        sections = json.loads(row.sections_json or "[]")
        page_list = _paginate_sections(sections)
        return ApiResponse(
            data={
                "mode": "signed",
                "version": row.version,
                "draft_version": row.draft_version,
                "model_name": row.model_name,
                "disclaimer": COMPLIANCE_DISCLAIMER,
                "readiness": _readiness(project, sections),
                "note": row.note,
                "pages": len(page_list),
                "page_list": page_list,
                "toc": [
                    {"no": sec.get("no", idx), "title": sec.get("title", "")}
                    for idx, sec in enumerate(sections, 1)
                ],
                "sections": sections,
            }
        )
    drafts = _draft_rows(db, pid, draft_version)
    if not drafts:
        raise HTTPException(status_code=400, detail="暂无可预览的草稿，请先生成应答草稿")
    sections = _assemble_sections(project, drafts, db)
    page_list = _paginate_sections(sections)
    return ApiResponse(
        data={
            "mode": "draft",
            "version": max(d.version for d in drafts),
            "model_name": _draft_model_name(drafts),
            "disclaimer": COMPLIANCE_DISCLAIMER,
            "readiness": _readiness(project, sections),
            "pages": len(page_list),
            "page_list": page_list,
            "toc": [
                {"no": sec.get("no", idx), "title": sec.get("title", "")}
                for idx, sec in enumerate(sections, 1)
            ],
            "sections": sections,
        }
    )


@router.get("/projects/{pid}/bid-doc/readiness", response_model=ApiResponse)
def bid_doc_readiness(
    pid: int,
    draft_version: int | None = None,
    signed_version: int | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """交付就绪检查：签发前预览阻断项与人工待办清单，不改任何数据。"""
    project = get_project(db, pid, user)
    if signed_version is not None:
        sections = json.loads(_get_signed_doc(db, pid, signed_version).sections_json or "[]")
    else:
        drafts = _draft_rows(db, pid, draft_version)
        if not drafts:
            raise HTTPException(status_code=400, detail="暂无可检查的草稿，请先生成应答草稿")
        sections = _assemble_sections(project, drafts, db)
    return ApiResponse(data=_readiness(project, sections))


@router.get("/projects/{pid}/bid-doc/export")
def export_bid_doc(
    pid: int,
    draft_version: int | None = None,
    signed_version: int | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    project = get_project(db, pid, user)
    if signed_version is None:
        raise HTTPException(status_code=400, detail="AI 生成标书须先人工确认签发，请先签发版本后再导出")
    row = _get_signed_doc(db, pid, signed_version)
    sections = json.loads(row.sections_json or "[]")
    # 兜底：已签发版本若仍含污染（如旧版本），导出前再拦一次
    readiness = _readiness(project, sections)
    if not readiness["ready"]:
        raise HTTPException(
            status_code=422,
            detail={"message": "该版本存在阻断项，请修复后重新签发再导出", "blocking": readiness["blocking"]},
        )
    return _docx_response(project, sections, f"-签发v{row.version}")
