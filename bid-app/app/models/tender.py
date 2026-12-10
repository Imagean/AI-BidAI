"""招投标业务核心模型（W1 范围：项目/公告/商机/日历/通知）。"""
from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.models.user import utcnow


class TenderProject(Base):
    """招标项目（本产品的主业务实体）。"""

    __tablename__ = "tender_project"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), index=True)
    tender_no: Mapped[str] = mapped_column(String(128), default="", index=True)  # 招标编号
    tenderer: Mapped[str] = mapped_column(String(255), default="")  # 招标人
    region: Mapped[str] = mapped_column(String(64), default="")  # 地区
    industry: Mapped[str] = mapped_column(String(64), default="")  # 行业
    budget: Mapped[str] = mapped_column(String(64), default="")  # 预算（万元，原文表述）
    status: Mapped[str] = mapped_column(String(32), default="opportunity", index=True)
    # opportunity候选 following跟进 decided已投 abandoned已放弃
    stage: Mapped[str] = mapped_column(String(32), default="parse_pending", index=True)
    # parse_pending待解析 parsing解析中 analyzed已抽取 checking自查中 drafting编制中 ready待递交 submitted已递交
    submit_deadline: Mapped[date | None] = mapped_column(Date, nullable=True)  # 递交截止
    open_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # 开标时间
    remark: Mapped[str] = mapped_column(Text, default="")
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("user.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class TenderFile(Base):
    """项目关联文件（公告正文/技术需求书/答疑文件）。"""

    __tablename__ = "tender_file"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("tender_project.id", ondelete="CASCADE"), index=True)
    file_type: Mapped[str] = mapped_column(String(32), default="tender_doc")  # tender_doc/attachment/clarification
    file_name: Mapped[str] = mapped_column(String(255))
    file_path: Mapped[str] = mapped_column(String(512))
    parse_status: Mapped[str] = mapped_column(String(32), default="pending", index=True)  # pending/parsing/done/failed
    version: Mapped[int] = mapped_column(Integer, default=1)  # 答疑合并版本
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Announcement(Base):
    """采购公告（商机雷达的数据源）。"""

    __tablename__ = "announcement"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(512), index=True)
    source: Mapped[str] = mapped_column(String(128), default="")  # 来源平台
    region: Mapped[str] = mapped_column(String(64), default="")
    industry: Mapped[str] = mapped_column(String(64), default="")
    budget: Mapped[str] = mapped_column(String(64), default="")
    publish_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    deadline: Mapped[date | None] = mapped_column(Date, nullable=True)
    summary: Mapped[str] = mapped_column(Text, default="")  # 公告摘要/关键要求
    file_path: Mapped[str] = mapped_column(String(512), default="")
    source_url: Mapped[str] = mapped_column(String(512), default="")  # 公告原文链接（爬取来源）
    match_status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    # pending待匹配 matched已匹配 dismissed已忽略
    match_score: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 匹配度0-100
    match_reason: Mapped[str] = mapped_column(Text, default="")  # 匹配/缺口说明
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Opportunity(Base):
    """商机（公告 → 候选 → 转正式项目/放弃）。"""

    __tablename__ = "opportunity"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    announcement_id: Mapped[int] = mapped_column(ForeignKey("announcement.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("tender_project.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(32), default="candidate", index=True)
    # candidate候选 following跟进 converted已转项目 abandoned已放弃
    abandon_reason: Mapped[str] = mapped_column(String(255), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class BidCalendar(Base):
    """投标日历（关键节点提醒）。"""

    __tablename__ = "bid_calendar"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("tender_project.id", ondelete="CASCADE"), index=True)
    event_type: Mapped[str] = mapped_column(String(32))  # clarify答疑截止 submit递交截止 open开标 custom
    event_name: Mapped[str] = mapped_column(String(255))
    event_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    reminded: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Notice(Base):
    """站内通知。"""

    __tablename__ = "notice"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(255))
    content: Mapped[str] = mapped_column(Text, default="")
    level: Mapped[str] = mapped_column(String(16), default="info")  # info/warning/danger
    is_read: Mapped[bool] = mapped_column(default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
