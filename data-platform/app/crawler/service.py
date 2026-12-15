"""爬虫服务：多页抓取 + 限速 + 按标题去重入库（写共享 announcement 表）。

可选抓取详情页：保存公告正文，并在允许时下载招标文件附件（PDF/DOC/ZIP 等）。
"""
import json
import logging
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from sqlalchemy import Boolean, Date, DateTime, Integer, String, Text

from app.core.config import get_settings
from app.crawler.base import DEFAULT_UA, BaseAdapter, CrawledItem, get_adapter, polite_sleep

logger = logging.getLogger(__name__)
settings = get_settings()

_UNSAFE_NAME_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')


def safe_source_url(url: str | None) -> str:
    """仅允许 http/https 链接（阻断 javascript: 等 XSS 协议）。"""
    value = (url or "").strip()
    return value if re.match(r"^https?://", value, re.IGNORECASE) else ""


def sanitize_filename(name: str, max_len: int = 100) -> str:
    """文件名清洗：去除路径与非法字符（上传落盘与附件保存共用）。"""
    return _UNSAFE_NAME_RE.sub("_", Path(name or "file").name)[:max_len] or "file"


def _safe_filename(name: str, url: str) -> str:
    """附件落盘文件名：去掉非法字符，保留后缀；无后缀时从 URL 推断。"""
    base = sanitize_filename(name, 80)
    suffix = Path(base).suffix
    if not suffix:
        suffix = Path(url.split("?", 1)[0]).suffix or ".bin"
        base = f"{base or 'attachment'}{suffix}"
    return base


class Base(DeclarativeBase):
    pass


class AnnouncementRow(Base):
    """与 bid-app 共享的 announcement 表的只写映射（仅填爬取相关列）。"""

    __tablename__ = "announcement"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(512), index=True)
    source: Mapped[str] = mapped_column(String(128), default="")
    region: Mapped[str] = mapped_column(String(64), default="")
    industry: Mapped[str] = mapped_column(String(64), default="")
    budget: Mapped[str] = mapped_column(String(64), default="")
    publish_date: Mapped[object | None] = mapped_column(Date, nullable=True)
    deadline: Mapped[object | None] = mapped_column(Date, nullable=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    file_path: Mapped[str] = mapped_column(String(512), default="")
    source_url: Mapped[str] = mapped_column(String(512), default="")
    match_status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    match_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    match_reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[object] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


_engine = None
_engine_url = ""
_SessionLocal = None
_session_lock = threading.Lock()


def make_session():
    """复用进程级 engine/sessionmaker（按 DATABASE_URL 切换重建）。

    正式环境建表由 bid-app Alembic 迁移负责；仅测试环境自动 create_all。
    """
    global _engine, _engine_url, _SessionLocal
    url = settings.DATABASE_URL
    with _session_lock:
        if _engine is None or _engine_url != url:
            connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
            _engine = create_engine(url, connect_args=connect_args, pool_pre_ping=True)
            if settings.APP_ENV == "test":
                Base.metadata.create_all(bind=_engine)
            _engine_url = url
            _SessionLocal = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False)
    return _SessionLocal()


# 兼容历史调用方（内部/测试），新代码统一使用 make_session
_make_session = make_session


def run_crawl(
    source_code: str,
    keyword: str,
    pages: int = 1,
    rate_limit_seconds: float = 2.0,
    timeout: float = 15.0,
    with_detail: bool = False,
    download_files: bool = False,
    max_files_per_item: int = 2,
    exclude_keywords: list[str] | None = None,
    **opts,
) -> dict:
    """抓取指定站点多页结果并去重入库。opts 为站点特定参数（如自定义列表页URL）。

    with_detail=True 时额外抓详情页，正文存为 storage/real_tender/<source>/<id>/detail.txt；
    download_files=True 时下载详情页附件（受 max_files_per_item 限制），并写入 file_path。
    """
    adapter: BaseAdapter = get_adapter(source_code)
    err = adapter.validate_opts(**opts)
    if err:
        raise ValueError(err)
    found, imported, duplicates = 0, 0, 0
    skipped = 0
    detail_fetched, files_downloaded = 0, 0
    errors, file_errors = [], []
    crawled_items: list[dict] = []
    max_files_per_item = max(0, min(int(max_files_per_item), 5))
    exclude = [k for k in (exclude_keywords or []) if k]

    db = make_session()
    try:
        for page in range(1, pages + 1):
            try:
                items = adapter.fetch(keyword, page, timeout=timeout, **opts)
            except Exception as exc:  # 单页失败不中断整体
                errors.append(f"第{page}页抓取失败: {exc}")
                continue
            found += len(items)
            for item in items:
                if exclude and any(k in item.title for k in exclude):
                    skipped += 1
                    crawled_items.append(
                        {
                            "title": item.title,
                            "status": "skipped",
                            "region": item.region,
                            "budget": item.budget,
                            "source_url": safe_source_url(item.source_url),
                        }
                    )
                    continue
                try:
                    exists = db.query(AnnouncementRow).filter(AnnouncementRow.title == item.title).first()
                    if exists:
                        duplicates += 1
                        crawled_items.append(
                            {
                                "id": exists.id,
                                "title": item.title,
                                "status": "duplicate",
                                "region": item.region,
                                "budget": item.budget,
                                "source_url": safe_source_url(item.source_url),
                            }
                        )
                        continue
                    row = AnnouncementRow(
                        title=item.title,
                        source=item.source or adapter.name,
                        region=item.region,
                        budget=item.budget,
                        publish_date=item.publish_date,
                        deadline=item.deadline,
                        summary=item.summary,
                        source_url=item.source_url,
                    )
                    db.add(row)
                    db.commit()  # 先落库拿到 id，保证详情抓取失败也不丢公告
                    imported += 1
                    crawled_items.append(
                        {
                            "id": row.id,
                            "title": item.title,
                            "status": "imported",
                            "region": item.region,
                            "budget": item.budget,
                            "source_url": safe_source_url(item.source_url),
                        }
                    )
                except Exception as exc:
                    db.rollback()
                    errors.append(f"入库失败「{item.title[:30]}」: {exc}")
                    continue

                if not (with_detail and item.source_url):
                    continue
                try:
                    detail = adapter.fetch_detail(item.source_url, timeout=timeout)
                    detail_fetched += 1
                    save_dir = Path(settings.STORAGE_DIR) / "real_tender" / adapter.code / str(row.id)
                    save_dir.mkdir(parents=True, exist_ok=True)
                    detail_path = save_dir / "detail.txt"
                    detail_path.write_text(detail.text, encoding="utf-8")
                    saved_files = []
                    primary = ""
                    if download_files:
                        for name, file_url in detail.attachments[:max_files_per_item]:
                            try:
                                resp = httpx.get(
                                    file_url,
                                    headers={"User-Agent": DEFAULT_UA, "Referer": item.source_url},
                                    timeout=max(timeout, 30.0),
                                    follow_redirects=True,
                                )
                                resp.raise_for_status()
                                target = save_dir / _safe_filename(name, file_url)
                                target.write_bytes(resp.content)
                                files_downloaded += 1
                                saved_files.append({"name": name, "url": file_url, "file": target.name})
                                primary = primary or str(target)
                            except Exception as exc:  # 单个附件失败不影响其余
                                file_errors.append(f"附件下载失败「{name[:30]}」: {exc}")
                    (save_dir / "manifest.json").write_text(
                        json.dumps(
                            {
                                "title": item.title,
                                "source_url": item.source_url,
                                "detail_text": detail_path.name,
                                "attachments": saved_files,
                                "all_attachments": [{"name": n, "url": u} for n, u in detail.attachments],
                            },
                            ensure_ascii=False,
                            indent=2,
                        ),
                        encoding="utf-8",
                    )
                    row.file_path = primary or str(detail_path)
                    db.commit()
                except Exception as exc:  # 详情失败只记录，不影响公告入库
                    db.rollback()
                    file_errors.append(f"详情抓取失败「{item.title[:30]}」: {exc}")
                polite_sleep(rate_limit_seconds)
            if page < pages:
                polite_sleep(rate_limit_seconds)
    finally:
        db.close()
    result = {
        "source": adapter.code,
        "source_name": adapter.name,
        "keyword": keyword,
        "pages": pages,
        "found": found,
        "imported": imported,
        "duplicates": duplicates,
        "skipped": skipped,
        "detail_fetched": detail_fetched,
        "files_downloaded": files_downloaded,
        "items": crawled_items[:100],
        "errors": errors[:20],
        "file_errors": file_errors[:20],
    }
    logger.info("crawl done: %s", result)
    return result
