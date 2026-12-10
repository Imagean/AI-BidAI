"""MCP server：filesystem（招标/标书库文件只读访问）。

独立运行：python -m app.mcp.filesystem_server（stdio）
"""
import time
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from app.core.config import get_settings

mcp = MCPServer("bid-filesystem", instructions="招标文件与标书库只读访问，路径限定在存储目录内。")


def _safe_path(rel_path: str) -> Path:
    """路径白名单：限制在 STORAGE_DIR 内，防目录穿越。"""
    root = Path(get_settings().STORAGE_DIR).resolve()
    target = (root / rel_path).resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"路径越界：{rel_path}")
    return target


# ---------- 核心函数（供 registry 进程内直连与测试） ----------
def list_tender_files(db=None) -> dict:
    root = Path(get_settings().STORAGE_DIR) / "tenders"
    if not root.exists():
        return {"count": 0, "files": []}
    files = [
        {
            "name": p.name,
            "size_kb": round(p.stat().st_size / 1024, 1),
            "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime)),
        }
        for p in sorted(root.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True)[:50]
        if p.is_file()
    ]
    return {"count": len(files), "files": files}


def read_text_file(db=None, rel_path: str = "", max_chars: int = 2000) -> dict:
    target = _safe_path(rel_path)
    if not target.exists():
        raise FileNotFoundError(f"文件不存在：{rel_path}")
    text = target.read_text("utf-8", errors="ignore")[:max_chars]
    return {"path": rel_path, "chars": len(text), "preview": text}


def search_text_files(db=None, keyword: str = "", max_hits: int = 10) -> dict:
    """在存储目录文本类文件中全文搜索关键词（简易文件库检索）。"""
    root = Path(get_settings().STORAGE_DIR)
    hits = []
    if keyword:
        for p in root.rglob("*"):
            if not p.is_file() or p.suffix.lower() not in {".txt", ".md", ".json", ".csv"}:
                continue
            try:
                text = p.read_text("utf-8", errors="ignore")
            except OSError:
                continue
            if keyword in text:
                pos = text.find(keyword)
                hits.append({"file": str(p.relative_to(root)), "excerpt": text[max(0, pos - 40) : pos + 80]})
            if len(hits) >= max_hits:
                break
    return {"keyword": keyword, "count": len(hits), "hits": hits}


# ---------- MCP tool 包装 ----------
@mcp.tool()
def tool_list_tender_files() -> dict:
    """列出招标文件库中的文件（名称/大小/修改时间）。"""
    return list_tender_files()


@mcp.tool()
def tool_read_text_file(rel_path: str, max_chars: int = 2000) -> dict:
    """读取存储目录内文本文件的前 max_chars 字符。"""
    return read_text_file(rel_path=rel_path, max_chars=max_chars)


@mcp.tool()
def tool_search_text_files(keyword: str, max_hits: int = 10) -> dict:
    """在文件库中全文搜索关键词，返回命中文件与摘录。"""
    return search_text_files(keyword=keyword, max_hits=max_hits)


if __name__ == "__main__":
    mcp.run("stdio")
