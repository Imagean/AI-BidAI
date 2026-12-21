"""标书草稿组装、签发与导出路由。"""

import io
import json
import re
import zipfile
from pathlib import Path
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
    MaterialChapterBinding,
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


# ===== 内容层净化：跨项目串料 / 自曝口吻（可交付标书） =====
# 跨项目业绩签名：这些词出现在应答正文、却不在本项目上下文里时，判定为 RAG 串项目幻觉，
# 必须剥离。选择"具体项目/行业专名"而非泛词，避免误伤合法响应。
_CROSS_PROJECT_SIGNALS = (
    "银行数据中心", "机房扩容", "容灾方案", "等保四级", "金融行业", "等保三级",
    "智慧校园", "一卡通", "数据中台", "数据治理", "数据标准", "数据质量",
    "数据安全一体化", "政务数据治理", "教务系统", "图书馆系统",
    "某区实验学校", "某酒店翻新", "装修工程", "翻新改造", "建筑装修装饰",
    "系统集成", "F10-", "数据中心应答", "智慧校园一卡通应答",
)
# 自曝口吻：编制过程的内部核查状态，不该出现在递交招标人的标书正文。
# 覆盖"直接陈述缺口"与"软化变体"（需说明的是/未附/拟补充/予以补足等），
# 这类句子本质是"我方现在没有材料，以后补"，递交招标人等于自曝其短。
_SELF_DISCLOSURE_RE = re.compile(
    r"经核查|经核对|尚未提供|尚未能定位|未能定位|未定位到|现有证据|现有材料|"
    r"暂无法|无法直接引用|无法佐证|部分符合|尚未达到|存在缺口|故本项判定|"
    r"未能提供|无法提供|缺乏|不具备相应|尚未取得|"
    # 软化变体：编制过程口吻 + 当前材料缺失 + 事后补交承诺
    r"需说明的是|需要说明的是|未附|未随附|未一并提供|"
    r"当前.{0,8}(?:未|没有|缺)|本项.{0,8}未(?:提供|附|定位)|"
    r"拟在.{0,12}(?:补充|提交)|拟通过.{0,16}补充|予以补足|"
    r"将(?:在|于).{0,12}补充|待补充|另行补充"
)
# 指代孤儿：跨项目串料证据被剥离后，"上述项目/同类工程"等指代失去先行词，
# 若不清理会留下"上述项目均已完成…"这类无根句，评委读到一头雾水。
_ORPHAN_REFERENCE_RE = re.compile(
    r"上述(?:项目|案例|业绩|工程|系统|方案)|前述(?:项目|案例|业绩|工程)|"
    r"同类工程(?:实施|项目|经验)|同类(?:工程|项目)实施方面"
)
# 演示/测试企业数据：企业档案里填的演示身份，绝不能出现在可交付标书。
# 仅用于扫描"投标人身份段"（含统一社会信用代码的段落），避免误伤技术方案里的"演示功能"。
_DEMO_IDENTITY_RE = re.compile(r"演示|DEMO|demo|示例|测试(?:公司|企业|单位)|test\s*corp|TBD", re.I)
# 分句切分：保留句末标点，便于精确剥离污染分句。
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？；])")
_CROSS_SIGNAL_WITH_CONTEXT_RE = re.compile(
    "|".join(re.escape(s) for s in _CROSS_PROJECT_SIGNALS)
)
# 净化后的兜底提示：明确要求人工核实，不掩盖"材料可能缺失"的风险。
_VERIFY_TODO = "【待填:本项证明材料请人工核实后补充真实情况】"


def _project_context_text(project: "TenderProject") -> str:
    """项目上下文：用于判断某业绩签名是否属于本项目，避免误删合法内容。"""
    return " ".join(
        str(getattr(project, attr, "") or "")
        for attr in ("name", "industry", "region", "remark", "tenderer", "tender_no")
    )


def _sanitize_response_paragraph(project: "TenderProject", paragraph: str) -> str:
    """净化单条应答正文：剥离跨项目串料分句，自曝口吻改写为人工核实待填框。

    - 保留 Rxxx 编号前缀与所有"理解要求/正向承诺"分句；
    - 跨项目业绩签名仅在"本项目上下文查无此词"时剥离，合法行业词不误伤；
    - 自曝句（内部核查状态）不直接删除，转成待填框提示人工核实，不掩盖材料缺失风险；
    - 全段被剥离时保留一条通用正向承诺，避免制造空章。
    """
    match = re.match(r"^(R\d+\s*)", paragraph)
    prefix = match.group(1) if match else ""
    body = paragraph[len(prefix):] if prefix else paragraph
    context = _project_context_text(project)

    kept: list[str] = []
    self_disclosed = False
    for sentence in _SENTENCE_SPLIT_RE.split(body):
        if not sentence.strip():
            continue
        # 跨项目串料：命中异项目签名且本项目上下文无此词 → 剥离该分句
        signals = _CROSS_SIGNAL_WITH_CONTEXT_RE.findall(sentence)
        if signals and not any(sig in context for sig in signals):
            continue
        # 指代孤儿：证据分句被剥离后，"上述项目/同类工程"等指代失去先行词 → 剥离。
        # 仅当本项目上下文不含"工程/项目案例"这类词时才判定，避免误伤真正的工程类项目。
        orphans = _ORPHAN_REFERENCE_RE.findall(sentence)
        if orphans and "工程" not in context and "项目案例" not in context:
            continue
        # 自曝口吻：内部核查状态改写为人工核实待填框（同段只提示一次）
        if _SELF_DISCLOSURE_RE.search(sentence):
            if not self_disclosed:
                kept.append(_VERIFY_TODO)
                self_disclosed = True
            continue
        kept.append(sentence)

    cleaned = "".join(kept).strip()
    if not cleaned or cleaned == _VERIFY_TODO:
        cleaned = "我方完全响应本项要求，按招标文件规定执行。"
    return prefix + cleaned


def _sec_label(sec: dict) -> str:
    """章节展示标签：用 no + title 生成"第1章 投标函"，避免"第投标函章"重复措辞。"""
    title = (sec.get("title") or "").strip()
    no = sec.get("no")
    if no and title:
        return f"第{no}章 {title}"
    return title or "本章"


def _readiness(project: "TenderProject", sections: list[dict]) -> dict:
    """交付闸门：扫描组装后的章节，区分"阻断项(AI 污染)"与"人工待办(需企业填写)"。

    - blocking：空章、含糊占位符、AI 声明泄露、重复段落、跨项目串料、自曝口吻 —— AI 能控制却没做好，硬拦截。
    - manual_todo：结构化待填框 + 演示数据提示 —— 报价/工期/授权代表等决策要素、企业档案演示身份，人工核实替换，不拦截。

    内容层检测是兜底：正常路径已在 _sanitize_response_paragraph 净化；此处拦截净化规则遗漏
    或历史已签发版本（sections_json 固化的是旧文本）里残留的跨项目串料/自曝口吻。
    """
    blocking: list[dict] = []
    manual: list[dict] = []
    context = _project_context_text(project)
    for sec in sections:
        title = sec.get("title", "")
        paras = [str(p) for p in (sec.get("paragraphs") or [])]
        # 空章 = 段落列表为空或全空白；结构化待填框属合法占位（人工待办），不算空章。
        meaningful = [p for p in paras if p.strip()]
        label = _sec_label(sec)
        if not meaningful:
            blocking.append({"code": "EMPTY_SECTION", "section": title, "message": f"{label}无任何内容"})
        seen: set[str] = set()
        for p in paras:
            key = re.sub(r"\s+", "", p)
            if key and key in seen:
                blocking.append({"code": "DUPLICATE", "section": title, "message": f"{label}存在重复段落"})
                break
            seen.add(key)
            if VAGUE_PLACEHOLDER_RE.search(p):
                blocking.append({"code": "VAGUE_PLACEHOLDER", "section": title, "message": f"{label}含含糊占位符：{p[:40]}"})
            if AI_DISCLOSURE_RE.search(p):
                blocking.append({"code": "AI_DISCLOSURE", "section": title, "message": f"{label}含 AI 声明/免责声明"})
            # 内容兜底只扫「RAG 应答正文」（带 Rxxx 编号前缀）。
            # 附件材料/证书清单/投标函等段落来自企业真实信息或用户人工确认，
            # 其中的行业词（如 ISO 证书认证范围含"系统集成"）是合法内容，不得当串料误伤。
            if re.match(r"^R\d{3,}\s", p):
                # 跨项目串料（本项目上下文查无此签名）
                cross = [s for s in _CROSS_SIGNAL_WITH_CONTEXT_RE.findall(p) if s not in context]
                if cross:
                    blocking.append({"code": "CROSS_PROJECT", "section": title, "message": f"{label}含跨项目串料：{cross[0]}"})
                # 自曝口吻（编制过程内部核查状态，不该递交招标人）
                if _SELF_DISCLOSURE_RE.search(p) and _VERIFY_TODO not in p:
                    blocking.append({"code": "SELF_DISCLOSURE", "section": title, "message": f"{label}含自曝口吻：{p[:40]}"})
                # 指代孤儿（串料证据被删后遗留的"上述项目/同类工程"无根句）
                if _ORPHAN_REFERENCE_RE.search(p) and "工程" not in context and "项目案例" not in context:
                    blocking.append({"code": "ORPHAN_REFERENCE", "section": title, "message": f"{label}含指代孤儿句：{p[:40]}"})
            # 演示数据：投标人身份段含演示标记 → 软提示（人工待办），不拦截签发，
            # 但明确警示正式递交前必须替换为真实企业信息。
            if "统一社会信用代码" in p and _DEMO_IDENTITY_RE.search(p):
                manual.append({"code": "DEMO_IDENTITY", "section": title, "field": "投标人真实身份",
                               "message": f"⚠ {label}投标人身份为演示/测试数据，正式递交前必须替换为真实企业名称与信用代码：{p[:40]}"})
        for field in TODO_FIELD_RE.findall("\n".join(paras)):
            manual.append({"code": "TODO", "section": title, "field": field, "message": f"{label}待填写：{field}"})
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


# 章节标题噪声：目录页里混入的纯页码行、表格列头、孤立符号，不能当章节标题。
_NOISE_TITLE_FULL_RE = re.compile(
    r"^-?\s*[-—–]*\s*第?\s*\d+\s*页?\s*[-—–]*\s*$"  # -第76页- / 第76页 / --1--
    r"|^\d+[\.、]?\s*$"                                  # 纯序号
    r"|^[\-—–_.、·\s]+$"                                  # 纯符号
)
_NOISE_TITLE_WORDS = {
    "序号", "名称", "项目", "内容", "备注", "页码", "格式", "投标文件格式",
    "目录", "投标文件目录", "附件", "附表", "续", "续表", "表格", "共", "第", "页",
}
# 未闭合括号：目录换行把"（如适用""（货物"截断，按开括号补回右括号。
_UNCLOSED_PAREN_RE = re.compile(r"[（(][^）)]*$")


def _clean_format_title(title: str) -> str:
    text = re.sub(r"^[《【（(\s]+|[》】）)\s]+$", "", (title or "").strip())
    text = re.sub(r"[（(]如适用[）)]?", "", text)
    # 剔除纯页码/纯序号/纯符号/表格列头噪声
    if _NOISE_TITLE_FULL_RE.match(text) or text in _NOISE_TITLE_WORDS:
        return ""
    # 未闭合括号补全，避免"中小企业声明函（货物"这种断句进目录
    text = _UNCLOSED_PAREN_RE.sub(lambda m: m.group(0) + "）", text)
    text = re.sub(r"\s+", " ", text).strip(" ：:、.。")
    return text[:60]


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


_MATERIAL_ATTACH_MARK = "【附件材料】"


def _confirmed_materials(db: Session, project: TenderProject) -> list[MaterialChapterBinding]:
    """读取本项目归属人已确认的材料绑定；无主项目仅取 NULL 共享（管理员）。"""
    owner = parse_owner_id(getattr(project, "owner_id", None))
    query = db.query(MaterialChapterBinding).filter(
        MaterialChapterBinding.project_id == project.id,
        MaterialChapterBinding.status == "confirmed",
    )
    # 归属与 _assemble_sections 的证书读取保持同一口径，绝不跨租户
    query = query.filter(MaterialChapterBinding.owner_id == owner)
    return query.order_by(MaterialChapterBinding.id).all()


def _material_attachment_paragraphs(bindings: list[MaterialChapterBinding]) -> dict[int, list[str]]:
    """按章节号归类已确认材料的附件段落（材料名 + 清洗后的摘要 + 原件随附说明）。

    标段是递交招标人的正式文件：①绝不写本地绝对路径；②材料名去掉扩展名；
    ③摘要走统一清洗（去畸形空格/重复标题/半截残句），兼容历史已入库的脏摘要；
    ④不再用方括号技术标记，改用书面语。原件实体由 export-bundle 按章节打包。
    """
    from app.services.material_matcher import clean_material_text

    by_chapter: dict[int, list[str]] = {}
    for b in bindings:
        if b.chapter_no is None:
            continue
        # 材料名去掉扩展名，避免".docx"这类技术后缀进正文
        display_name = re.sub(r"\.(docx?|pdf|txt|jpe?g|png)$", "", b.file_name or "", flags=re.I).strip() or "证明材料"
        # 展示层再清洗一遍：历史绑定里已存的脏摘要也能收干净
        summary = clean_material_text(b.summary or "", display_name).rstrip("。，、；：")
        # 历史摘要本身可能已被截断成残句（如"营业收入 32"）：去掉悬空的截断尾巴，
        # 用规范收尾提示替代，避免评委读到半截数字/词。
        if summary.endswith("…") or re.search(r"[，、：]\s*$", summary):
            summary = summary.rstrip("… ，、：") + "（详见原件）"
        para = (
            f"{_MATERIAL_ATTACH_MARK}{display_name}：{summary}。"
            f"原件随本投标文件附件提供，请人工核对。"
        )
        by_chapter.setdefault(b.chapter_no, []).append(para)
    return by_chapter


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
    material_lines = _material_attachment_paragraphs(_confirmed_materials(db, project))

    format_titles = _extract_format_chapters(db, project.id)
    if format_titles:
        sections = [{"no": idx, "title": title, "paragraphs": []} for idx, title in enumerate(format_titles, 1)]
        for d in drafts:
            req = reqs.get(d.requirement_id) if d.requirement_id else None
            prefix = f"{req.item_no} " if req else ""
            # 内容层净化：剥离跨项目串料、自曝口吻，避免污染流进签发快照
            paragraph = _sanitize_response_paragraph(project, f"{prefix}{d.content}")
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
        # 已确认材料按章节号填入对应章节（未确认的 pending 建议不会进这里）
        for sec in sections:
            attach = material_lines.get(sec["no"]) or []
            if attach:
                sec["paragraphs"] = list(attach) + sec["paragraphs"]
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
        paragraph = _sanitize_response_paragraph(project, f"{prefix}{d.content}")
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
    # 回退五章：已确认材料按章节号填入；超出 1-5 的归入第 2 章资格证明文件
    for sec in sections:
        attach = material_lines.get(sec["no"]) or []
        if sec["no"] == 2:
            attach = attach + [p for no, lines in material_lines.items() if no not in {1, 2, 3, 4, 5} for p in lines]
        if attach:
            sec["paragraphs"] = list(attach) + sec["paragraphs"]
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


def _build_docx_bytes(project: TenderProject, sections: list[dict], include_disclaimer: bool = False) -> bytes:
    """生成标书 docx 字节（供单文件导出与含附件包导出共用）。"""
    from docx import Document
    from docx.enum.text import WD_BREAK
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    document = Document()

    def _cjk_style(style, *, name="SimSun", size_pt=None, bold=None, color=None):
        """钉死样式的中文字体（eastAsia）——Word 内置标题样式只设西文字体，
        中文会回退到主题 Light 字体，导致同一文档里标题有的粗有的细。"""
        style.font.name = name
        if size_pt is not None:
            style.font.size = Pt(size_pt)
        if bold is not None:
            style.font.bold = bold
        if color is not None:
            style.font.color.rgb = color
        rpr = style.element.get_or_add_rPr()
        rfonts = rpr.get_or_add_rFonts()
        rfonts.set(qn("w:eastAsia"), name)

    # 正文：宋体小四、首行缩进两字符
    _cjk_style(document.styles["Normal"], size_pt=12, bold=False, color=RGBColor(0, 0, 0))
    # 标题统一：宋体加粗黑色，封面标题 / 目录 / 章标题字重一致
    _cjk_style(document.styles["Title"], size_pt=22, bold=True, color=RGBColor(0, 0, 0))
    _cjk_style(document.styles["Heading 1"], size_pt=15, bold=True, color=RGBColor(0, 0, 0))

    document.add_heading(f"{project.name} 投标文件", level=0)
    info = document.add_paragraph()
    info.add_run(f"招标编号：{project.tender_no or _todo('招标编号')}    招标人：{project.tenderer or _todo('招标人名称')}").bold = True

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
    return buf.getvalue()


def _docx_response(
    project: TenderProject, sections: list[dict], suffix: str = "", include_disclaimer: bool = False
):
    """导出正式标书 Word（单文件，不含附件包）。

    默认不写入任何 AI 声明/免责声明——那是产品内部合规元信息，不属于递交给招标人的标书正文；
    预览与签发响应仍通过 API 的 disclaimer 字段对外提示，满足 PRD §11 追溯要求。
    """
    content = _build_docx_bytes(project, sections, include_disclaimer)
    filename = quote(f"{project.name}-投标文件{suffix}.docx")
    return StreamingResponse(
        io.BytesIO(content),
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


@router.get("/projects/{pid}/bid-doc/export-bundle")
def export_bid_doc_bundle(
    pid: int,
    signed_version: int | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """导出「标书 + 已确认材料原件」打包：docx + 附件/<章节>/<原件> + 附件清单.md。

    与单文件 export 走同一份签发快照与交付闸门；未确认材料不在包内。
    """
    project = get_project(db, pid, user)
    if signed_version is None:
        raise HTTPException(status_code=400, detail="请先签发版本后再导出附件包")
    row = _get_signed_doc(db, pid, signed_version)
    sections = json.loads(row.sections_json or "[]")
    readiness = _readiness(project, sections)
    if not readiness["ready"]:
        raise HTTPException(
            status_code=422,
            detail={"message": "该版本存在阻断项，请修复后重新签发再导出", "blocking": readiness["blocking"]},
        )

    docx_bytes = _build_docx_bytes(project, sections)
    bindings = _confirmed_materials(db, project)
    safe_name = re.sub(r"[^\w\u4e00-\u9fa5-]", "_", project.name)[:60] or "投标文件"
    zbuf = io.BytesIO()
    manifest_lines = [
        f"# {project.name} 投标文件附件清单",
        "",
        f"签发版本：v{row.version}",
        f"已确认材料：{len(bindings)} 份",
        "",
        "| 序号 | 材料文件 | 归属章节 | 摘要 |",
        "| --- | --- | --- | --- |",
    ]
    with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{safe_name}-投标文件.docx", docx_bytes)
        for idx, b in enumerate(bindings, 1):
            chapter_label = f"第{b.chapter_no}章 {b.chapter_title}" if b.chapter_no else "未指定章节"
            manifest_lines.append(
                f"| {idx} | {b.file_name} | {chapter_label} | {(b.summary or '').replace('|', '/')[:80]} |"
            )
            src = Path(b.file_path)
            if src.exists() and src.is_file():
                zf.write(src, arcname=f"附件/{chapter_label}/{b.file_name}")
        zf.writestr("附件清单.md", "\n".join(manifest_lines))

    filename = quote(f"{project.name}-投标文件含附件包-v{row.version}.zip")
    return StreamingResponse(
        io.BytesIO(zbuf.getvalue()),
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )
