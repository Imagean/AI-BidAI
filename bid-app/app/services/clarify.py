"""澄清函草稿生成：规则模板兜底 + 可选 LLM 润色（API 路由与 Agent 共用）。"""
from datetime import date

from app.core import llm
from app.core.config import get_settings

settings = get_settings()

CLARIFY_PROMPT = """你是投标商务专员。将以下澄清问题整理为一封正式的《招标文件澄清问题函》。
格式要求：标题、称谓（致招标人）、引言、逐条列出问题（保留原意、表述严谨）、结尾（请求书面答复+落款占位）。
直接输出函件正文，不要解释。"""


def clarify_template(project_name: str, questions: list[str], extra_context: str = "") -> str:
    """生成《招标文件澄清问题函》正文模板。"""
    lines = [
        f"关于《{project_name}》招标文件的澄清问题函",
        "",
        "致招标人：",
        "",
        f"我方已仔细研读贵方《{project_name}》招标文件。为确保投标响应的准确性与完整性，"
        "现就招标文件中存在疑问的条款提请贵方书面澄清：",
        "",
    ]
    lines += [f"{i}. {q}" for i, q in enumerate(questions, 1)]
    if extra_context:
        lines += ["", f"补充说明：{extra_context}"]
    lines += [
        "",
        "请贵方在答疑截止时间前以书面形式予以答复。如上述问题涉及招标文件实质性内容变更，请依法以补充文件形式通知所有投标人。",
        "",
        "投标人（盖章）：____________",
        f"日期：{date.today().isoformat()}",
    ]
    return "\n".join(lines)


def clarify_draft(project_name: str, questions: list[str], extra_context: str = "") -> dict:
    """生成澄清函草稿：配置 LLM 时优先 LLM，失败/未配置回退规则模板。

    返回 {"mode": "llm"|"template", "title": str, "content": str}。
    """
    title = f"关于《{project_name}》招标文件的澄清问题函"
    if settings.LLM_API_KEY:
        q_block = "\n".join(f"{i}. {q}" for i, q in enumerate(questions, 1))
        prompt = (
            f"{CLARIFY_PROMPT}\n项目名称：{project_name}\n"
            + (f"补充背景：{extra_context}\n" if extra_context else "")
            + f"澄清问题：\n{q_block}"
        )
        draft = llm.llm_chat(prompt, timeout=60.0, scene="clarify")
        if draft:
            return {"mode": "llm", "title": title, "content": draft.strip()}
    return {"mode": "template", "title": title, "content": clarify_template(project_name, questions, extra_context)}
