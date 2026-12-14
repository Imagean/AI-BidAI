"""时间工具：数据库统一存 UTC，用户输入的日期/时间按服务器本地时区解释。

约定见 docs/05-数据库设计.md：时间字段带时区，应用层写 UTC。
"""
from datetime import date, datetime, time, timezone

LOCAL_TZ = datetime.now().astimezone().tzinfo


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def local_to_utc(day: date, at: time) -> datetime:
    """把本地日期 + 本地时刻转换为 UTC。"""
    return datetime.combine(day, at, tzinfo=LOCAL_TZ).astimezone(timezone.utc)


def ensure_utc(value: datetime) -> datetime:
    """naive 时间按本地时区解释；aware 时间直接换算为 UTC。"""
    if value.tzinfo is None:
        return value.replace(tzinfo=LOCAL_TZ).astimezone(timezone.utc)
    return value.astimezone(timezone.utc)


def iso_utc(value: datetime | None) -> str | None:
    """序列化为带 +00:00 的 ISO 字符串；SQLite 读出的 naive 值按 UTC 处理。"""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()
