"""文本兼容与清洗工具。"""
import ast


def unwrap_imported_text(raw: str) -> tuple[int, str]:
    """兼容历史导入脚本把 {'page': N, 'text': '...'} 字典写成段落的 DOCX。"""
    text = (raw or "").strip()
    if text.startswith("{") and "page" in text[:24] and "text" in text[:60]:
        try:
            obj = ast.literal_eval(text)
            if isinstance(obj, dict) and isinstance(obj.get("text"), str):
                return int(obj.get("page") or 0), obj["text"]
        except (ValueError, SyntaxError, TypeError):
            pass
    return 0, raw
