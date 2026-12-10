"""数据治理最小接口：库表统计与清洗（直接读写共享 announcement 表）。

复用 app/crawler/service.py 的 AnnouncementRow 映射与 _make_session 会话方式。
统一响应格式：{"code": 0, "message": "ok", "data": ...}
"""
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import func

from app.crawler.service import AnnouncementRow, _make_session

router = APIRouter()

TRUNCATE_LIMIT = 250
TRUNCATE_MARK = "[已截断]"


def _file_status(path_text: str) -> str:
    """文件体检：missing / corrupt / ok。PDF 查 %PDF 头，DOCX 查 ZIP 头。"""
    if not path_text:
        return "ok"
    path = Path(path_text)
    if not path.exists():
        return "missing"
    suffix = path.suffix.lower()
    try:
        head = path.read_bytes()[:4]
    except OSError:
        return "corrupt"
    if suffix == ".pdf" and not head.startswith(b"%PDF"):
        return "corrupt"
    if suffix in (".docx", ".xlsx", ".zip") and not head.startswith(b"PK"):
        return "corrupt"
    return "ok"


class CleanRequest(BaseModel):
    dry_run: bool = True


@router.get("/stats")
def stats():
    """公告库统计：总量 / 按来源分布 / 招标文件（已落盘）数。"""
    db = _make_session()
    try:
        total = db.query(func.count(AnnouncementRow.id)).scalar() or 0
        by_source_rows = (
            db.query(AnnouncementRow.source, func.count(AnnouncementRow.id))
            .group_by(AnnouncementRow.source)
            .all()
        )
        file_total = (
            db.query(func.count(AnnouncementRow.id))
            .filter(AnnouncementRow.file_path.isnot(None), AnnouncementRow.file_path != "")
            .scalar()
            or 0
        )
        file_rows = (
            db.query(AnnouncementRow.file_path)
            .filter(AnnouncementRow.file_path.isnot(None), AnnouncementRow.file_path != "")
            .all()
        )
    finally:
        db.close()
    statuses = [_file_status(path) for (path,) in file_rows]
    return {
        "code": 0,
        "message": "ok",
        "data": {
            "announcement_total": int(total),
            "announcement_by_source": {source or "": int(cnt) for source, cnt in by_source_rows},
            "tender_file_total": int(file_total),
            "file_missing": statuses.count("missing"),
            "file_corrupt": statuses.count("corrupt"),
            "file_ok": statuses.count("ok"),
        },
    }


@router.post("/clean/run")
def clean_run(body: CleanRequest):
    """扫描 announcement 表并清洗：空标题统计 / 超长标题截断加标记 / 重复标题保留最早一条。

    dry_run=True 只统计不落库；dry_run=False 真正截断标题并删除重复行。
    """
    db = _make_session()
    try:
        rows = db.query(AnnouncementRow).all()
        scanned = len(rows)
        non_empty = [r for r in rows if (r.title or "").strip()]
        empty = scanned - len(non_empty)
        truncated_rows = [r for r in non_empty if len(r.title) > TRUNCATE_LIMIT]

        groups: dict[str, list[AnnouncementRow]] = defaultdict(list)
        for r in non_empty:
            groups[r.title].append(r)
        # 保留最早一条（created_at 缺失排最后，再按 id 兜底）
        duplicate_groups = {
            title: sorted(rows_in_group, key=lambda r: (r.created_at is None, r.created_at or datetime(1970, 1, 1), r.id))
            for title, rows_in_group in groups.items()
            if len(rows_in_group) > 1
        }

        removed = 0
        if not body.dry_run:
            for r in truncated_rows:  # 超长标题截断并加标记（截后 ≤ 250，幂等）
                r.title = r.title[: TRUNCATE_LIMIT - len(TRUNCATE_MARK)] + TRUNCATE_MARK
            for keep_rows in duplicate_groups.values():
                for r in keep_rows[1:]:  # 真删重复，保留最早一条
                    db.delete(r)
                    removed += 1
            db.commit()
        file_statuses = [_file_status(r.file_path) for r in non_empty]
        return {
            "code": 0,
            "message": "ok",
            "data": {
                "dry_run": body.dry_run,
                "scanned": scanned,
                "empty": empty,
                "truncated": len(truncated_rows),
                "duplicate_groups": len(duplicate_groups),
                "removed": removed,
                "file_missing": file_statuses.count("missing"),
                "file_corrupt": file_statuses.count("corrupt"),
            },
        }
    finally:
        db.close()
