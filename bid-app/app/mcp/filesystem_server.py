"""MCP server：filesystem（招标/标书库文件只读访问）。

独立运行：python -m app.mcp.filesystem_server（stdio）
"""
import json
import time
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from app.core.config import get_settings
from app.core.ownership import parse_owner_id
from app.db.session import SessionLocal
from app.mcp.common import audited_call

mcp = MCPServer("bid-filesystem", instructions="招标文件与标书库只读访问，路径限定在存储目录内。")


def _safe_path(rel_path: str) -> Path:
    """路径白名单：限制在 STORAGE_DIR 内，防目录穿越。"""
    root = Path(get_settings().STORAGE_DIR).resolve()
    target = (root / rel_path).resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"路径越界：{rel_path}")
    return target


def _owned_file_paths(db, owner_id: int | None) -> set[Path] | None:
    """返回该用户所属项目登记过的文件完整路径集合；owner_id 为 None 时不限制。

    按完整路径而非文件名隔离，避免不同项目/用户存在同名文件时越权读取。
    """
    if owner_id is None:
        return None
    if db is None:
        # 指定了归属但没有 DB 会话：按最小权限拒绝，避免退化为全量放行
        return set()
    from app.models.tender import TenderFile, TenderProject

    root = Path(get_settings().STORAGE_DIR).resolve()

    def _abs(p: str) -> Path:
        # 与 _safe_path 统一按 STORAGE_DIR 基准解析，不依赖进程 CWD
        # （MCP stdio 独立进程的 CWD 与 API 进程不同）。绝对路径直接 resolve；
        # 历史相对值可能已含 storage 目录名前缀，剥离后拼到 root，避免双重叠加。
        path = Path(p)
        if path.is_absolute():
            return path.resolve()
        storage_name = root.name
        try:
            rel = path.relative_to(storage_name)
        except ValueError:
            rel = path
        return (root / rel).resolve()

    allowed: set[Path] = set()
    owned = db.query(TenderProject.id).filter(TenderProject.owner_id == owner_id).all()
    ids = [r[0] for r in owned]
    if ids:
        rows = db.query(TenderFile.file_path).filter(TenderFile.project_id.in_(ids)).all()
        for (fp,) in rows:
            if not fp:
                continue
            base = _abs(fp)
            allowed.add(base)
            # 派生质量报告 sidecar（documents.quality_path = file_path + ".quality.json"）
            # 与主文件同归属，一并纳入白名单，避免归属过滤后非管理员读不到质量报告。
            allowed.add(Path(str(base) + ".quality.json"))

    # 并入用户自己上传的附件抽取文本（agent_uploads/{token}.txt + 同名 .meta.json 绑定 user_id）。
    # 仅放行 meta.user_id 匹配调用者的文件，避免把他人附件纳入白名单。
    upload_dir = root / "agent_uploads"
    if upload_dir.exists():
        for meta_path in upload_dir.glob("*.meta.json"):
            try:
                meta = json.loads(meta_path.read_text("utf-8", errors="ignore"))
            except (OSError, ValueError):
                continue
            expected_owner = parse_owner_id(owner_id)
            # fail-closed：归属身份或 meta.user_id 任一解析失败即不放行，避免 None == None 误判相等
            if (
                expected_owner is not None
                and isinstance(meta, dict)
                and parse_owner_id(meta.get("user_id")) == expected_owner
            ):
                token = meta_path.name[: -len(".meta.json")]
                for candidate in (upload_dir / f"{token}.txt", upload_dir / f"{token}.meta.json"):
                    if candidate.exists():
                        allowed.add(candidate.resolve())
    return allowed


# ---------- 核心函数（供 registry 进程内直连与测试） ----------
def list_tender_files(db=None, owner_id: int | None = None) -> dict:
    root = Path(get_settings().STORAGE_DIR) / "tenders"
    if not root.exists():
        return {"count": 0, "files": []}
    allowed = _owned_file_paths(db, owner_id)
    files = [
        {
            "name": p.name,
            "size_kb": round(p.stat().st_size / 1024, 1),
            "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime)),
        }
        for p in sorted(root.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True)[:50]
        if p.is_file() and (allowed is None or p.resolve() in allowed)
    ]
    return {"count": len(files), "files": files}


def read_text_file(db=None, rel_path: str = "", max_chars: int = 2000, owner_id: int | None = None) -> dict:
    target = _safe_path(rel_path)
    allowed = _owned_file_paths(db, owner_id)
    # 有归属限制时，无权与不存在统一拒绝，避免通过错误差异探测他人文件是否存在；
    # 无限制调用（如内部单测）保留 FileNotFoundError 契约。
    if allowed is not None and target.resolve() not in allowed:
        raise ValueError("文件不可访问")
    if not target.exists():
        raise FileNotFoundError(f"文件不存在：{rel_path}")
    text = target.read_text("utf-8", errors="ignore")[:max_chars]
    return {"path": rel_path, "chars": len(text), "preview": text}


def search_text_files(db=None, keyword: str = "", max_hits: int = 10, owner_id: int | None = None) -> dict:
    """在存储目录文本类文件中全文搜索关键词（简易文件库检索）。"""
    root = Path(get_settings().STORAGE_DIR)
    allowed = _owned_file_paths(db, owner_id)
    hits = []
    if keyword:
        for p in root.rglob("*"):
            if not p.is_file() or p.suffix.lower() not in {".txt", ".md", ".json", ".csv"}:
                continue
            if allowed is not None and p.resolve() not in allowed:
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


# ---------- MCP tool 包装（归属隔离：显式 owner_id 或 MCP_OWNER_ID） ----------
@mcp.tool()
def tool_list_tender_files(owner_id: int | None = None) -> dict:
    """列出招标文件库中的文件（名称/大小/修改时间，按调用者归属隔离）。"""

    def call(owner: int) -> dict:
        with SessionLocal() as db:
            return list_tender_files(db=db, owner_id=owner)

    return audited_call(owner_id, "filesystem", "filesystem.list_tender_files", {}, call)


@mcp.tool()
def tool_read_text_file(rel_path: str, max_chars: int = 2000, owner_id: int | None = None) -> dict:
    """读取存储目录内文本文件的前 max_chars 字符（按调用者归属隔离）。"""

    def call(owner: int) -> dict:
        with SessionLocal() as db:
            return read_text_file(db=db, rel_path=rel_path, max_chars=max_chars, owner_id=owner)

    return audited_call(
        owner_id,
        "filesystem",
        "filesystem.read_text_file",
        {"rel_path": rel_path, "max_chars": max_chars},
        call,
    )


@mcp.tool()
def tool_search_text_files(keyword: str, max_hits: int = 10, owner_id: int | None = None) -> dict:
    """在文件库中全文搜索关键词，返回命中文件与摘录（按调用者归属隔离）。"""

    def call(owner: int) -> dict:
        with SessionLocal() as db:
            return search_text_files(db=db, keyword=keyword, max_hits=max_hits, owner_id=owner)

    return audited_call(
        owner_id,
        "filesystem",
        "filesystem.search_text_files",
        {"keyword": keyword, "max_hits": max_hits},
        call,
    )


if __name__ == "__main__":
    mcp.run("stdio")
