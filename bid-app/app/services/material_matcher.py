"""材料→章节识别归类服务（导入文件自动识别归属章节）。

设计原则（招投标红线）：AI 只产出 pending 建议，不直接进入标书正文；
人工确认后才转 confirmed 被组装器读取。规则优先、AI 兜底、全失败标低置信度待人工。
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

from app.core.llm import llm_chat, parse_llm_object

logger = logging.getLogger(__name__)

# 材料文本清洗：正文摘要在写入标书前必须去掉格式噪声、畸形空格、半截截断。
_SENTENCE_END_RE = re.compile(r"[。！？；!?;]")
_CJK = r"\u4e00-\u9fff"


def clean_material_text(text: str, file_name: str = "", limit: int = 160) -> str:
    """把提取出的材料原文清洗成可放进正式标书的摘要。

    处理：控制字符/全角空格 → 中文间畸形空格 → 文件名扩展名与重复标题 →
    按句末标点截完整句（不切半个数字/词）→ 兜底按词边界截断。
    """
    raw = (text or "").replace("\u3000", " ").replace("\xa0", " ")
    raw = "".join(ch for ch in raw if ch == "\n" or ch >= " ")
    # 中文标点后、中文字符前的多余空格："规定， 本公司" → "规定，本公司"
    raw = re.sub(rf"(?<=[{_CJK}，。；：、）】])\s+(?=[{_CJK}])", "", raw)
    # 中文字符与中文标点之间的空格："内 容" 中的孤立空格收窄
    raw = re.sub(rf"(?<=[{_CJK}])\s+(?=[，。；：、）】])", "", raw)
    raw = re.sub(r"\s*\n\s*", " ", raw).strip()
    if not raw:
        return "（未能提取文件文本，请人工核对原件）"

    # 去掉与文件名重复的开头标题（"中小企业声明函（货物）中小企业声明函（货物）本公司…"）
    stem = re.sub(r"\.(docx?|pdf|txt|jpe?g|png)$", "", file_name or "", flags=re.I).strip()
    if stem and raw.startswith(stem):
        raw = raw[len(stem):].lstrip(" ：:，(（)")
    # 去掉正文开头再次重复的第一句短标题（如"法定代表人授权书 本授权委托书声明…"）
    first_line = re.split(r"[。！？\n]", raw, 1)[0].strip()
    if first_line and len(first_line) <= 24 and raw.startswith(first_line):
        rest = raw[len(first_line):].lstrip(" ：:，(（")
        if rest and re.match(rf"[{_CJK}]", rest):
            raw = rest

    # 按完整句截断，避免"营业收入 32…"这种半截残句
    if len(raw) > limit:
        cut = raw[:limit]
        ends = [m.end() for m in _SENTENCE_END_RE.finditer(cut)]
        if ends and ends[-1] >= limit * 0.5:
            raw = cut[:ends[-1]]
        else:
            # 没有完整句：退到最后一个空格/标点边界，不切断数字与单位
            boundary = max(cut.rfind(" "), cut.rfind("，"), cut.rfind("、"))
            raw = cut[:boundary] if boundary >= limit * 0.6 else cut
    raw = raw.strip(" ，、；：")
    return raw or "（材料内容见原件）"

# 规则匹配：材料关键词 -> 章节标题关键词（命中任一即认为该材料属于含此词的章节）
_RULE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "担保函": ("担保", "保函", "履约保证"),
    "投标保证金": ("保证金", "投标保证"),
    "承诺书": ("承诺", "声明函"),
    "授权书": ("授权", "法人代表", "法定代表人"),
    "营业执照": ("营业执照", "资格证明", "资格"),
    "资质证书": ("资质", "资格证明", "资格"),
    "财务报表": ("财务", "财报", "资产负债"),
    "纳税": ("纳税", "税收", "税务"),
    "社保": ("社保", "社会保险", "人员"),
    "业绩": ("业绩", "类似项目", "合同"),
    "技术": ("技术", "方案", "服务"),
    "报价": ("报价", "开标一览", "价格"),
    "中小企业声明": ("中小企业", "声明函"),
    "残疾人福利": ("残疾人", "福利性单位"),
    "监狱企业": ("监狱企业",),
}

_FALLBACK_TITLE_HINTS = ("证明", "其他", "资格", "附件", "材料")


def _rule_match(file_name: str, text_head: str, titles: list[str]) -> tuple[int | None, str, float, str] | None:
    """规则匹配：返回 (chapter_no, chapter_title, confidence, reason) 或 None。

    三条优先级（越长越具体，避免泛词抢先）：
    1. 文件名优先于正文：文件名带强特征时，不被正文弱词稀释。
    2. 关键词按长度降序：如「中小企业声明」先于「技术」。
    3. 章节标题直接包含关键词者优先：如「授权书」直落授权书章，
       不被「法定代表人证明书」这类只含提示词的章节抢走。
    """
    for source, haystack in (("文件名", file_name), ("正文", text_head[:300])):
        for kw in sorted(_RULE_KEYWORDS, key=len, reverse=True):
            if kw not in haystack:
                continue
            # 优先：标题直接包含关键词本身
            exact = [i for i, t in enumerate(titles, 1) if kw in t]
            if exact:
                no = exact[0]
                return no, titles[no - 1], 0.9, f"规则命中「{kw}」({source})→章节标题直接匹配"
            # 其次：按 hints 原顺序找含提示词的章节
            for hint in _RULE_KEYWORDS[kw]:
                matches = [i for i, t in enumerate(titles, 1) if hint in t]
                if matches:
                    no = matches[0]
                    return no, titles[no - 1], 0.9, f"规则命中「{kw}」({source})→章节含「{hint}」"
    return None


def _fallback_match(titles: list[str]) -> tuple[int | None, str, float, str]:
    """兜底：归到证明/其他类章节，低置信度。"""
    for hint in _FALLBACK_TITLE_HINTS:
        for idx, title in enumerate(titles, 1):
            if hint in title:
                return idx, title, 0.35, f"未精确匹配，兜底归入含「{hint}」章节，请人工确认"
    return None, "", 0.2, "未匹配到任何章节，请人工指定"


def _ai_match(file_name: str, text_head: str, titles: list[str]) -> tuple[int | None, str, float, str, str] | None:
    """AI 兜底：让 LLM 从章节清单里选一个，并生成摘要。返回 (no, title, conf, reason, summary)。"""
    if not titles:
        return None
    numbered = "\n".join(f"{i}. {t}" for i, t in enumerate(titles, 1))
    prompt = (
        "你是标书编制助手。下面是一个待归入标书的文件，以及招标文件的投标文件格式章节清单。\n"
        "请判断这个文件最适合归入哪个章节，并写一段不超过80字的中文摘要供人工核对。\n"
        f"文件名：{file_name}\n文件正文节选：\n{text_head[:1500]}\n\n"
        f"章节清单：\n{numbered}\n\n"
        '只输出 JSON：{"chapter_no": <章节序号整数>, "summary": "<中文摘要>", "reason": "<简短理由>"}'
        "；若都不合适 chapter_no 填 0。"
    )
    meta: dict = {}
    raw = llm_chat(prompt, scene="default", meta=meta)
    obj = parse_llm_object(raw) if raw else None
    if not obj:
        return None
    try:
        no = int(obj.get("chapter_no") or 0)
    except (ValueError, TypeError):
        no = 0
    if not (1 <= no <= len(titles)):
        return None
    summary = str(obj.get("summary") or "").strip()[:500]
    reason = str(obj.get("reason") or "").strip()[:200] or "AI 归类"
    return no, titles[no - 1], 0.75, f"AI 识别：{reason}", summary


def classify_material(
    file_name: str, file_path: str, titles: list[str], use_ai: bool = True
) -> dict:
    """识别材料归属章节，返回 pending 建议字典。

    返回字段：chapter_no / chapter_title / match_source / confidence / reason / summary。
    """
    text_head = ""
    if file_path:
        try:
            text_head = _extract_text(Path(file_path))
        except Exception as exc:  # noqa: BLE001 解析失败不阻断归类
            logger.warning("材料文本提取失败 %s: %s", file_name, exc)

    rule = _rule_match(file_name, text_head, titles)
    if rule:
        no, title, conf, reason = rule
        return {
            "chapter_no": no,
            "chapter_title": title,
            "match_source": "rule",
            "confidence": conf,
            "reason": reason,
            "summary": _text_summary(text_head, file_name=file_name),
        }

    if use_ai:
        ai = _ai_match(file_name, text_head, titles)
        if ai:
            no, title, conf, reason, summary = ai
            return {
                "chapter_no": no,
                "chapter_title": title,
                "match_source": "ai",
                "confidence": conf,
                "reason": reason,
                "summary": clean_material_text(summary, file_name, 200) if summary
                           else _text_summary(text_head, file_name=file_name),
            }

    no, title, conf, reason = _fallback_match(titles)
    return {
        "chapter_no": no,
        "chapter_title": title,
        "match_source": "rule",
        "confidence": conf,
        "reason": reason,
        "summary": _text_summary(text_head, file_name=file_name),
    }


def _extract_text(path: Path) -> str:
    """复用附件文本提取（PDF/Word/纯文本）。"""
    from app.services.agent_attachments import extract_agent_file_text

    return extract_agent_file_text(path)


def _text_summary(text: str, limit: int = 160, file_name: str = "") -> str:
    """规则摘要：清洗原文后取完整句，绝不切出半截残句。"""
    return clean_material_text(text, file_name, limit)
