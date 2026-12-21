"""投标智能分析模块模型（解析/抽取/自查/评分/废标/草稿/资产/法规/竞对/任务/配置）。"""
from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.session import Base
from app.models.user import utcnow


class TenderChunk(Base):
    """招标文件解析后的文本块（按行，带章节与页码定位）。"""

    __tablename__ = "tender_chunk"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("tender_file.id", ondelete="CASCADE"), index=True)
    chapter: Mapped[str] = mapped_column(String(128), default="")  # 所属章节标题
    page_no: Mapped[int] = mapped_column(Integer, default=1)  # 页码（1 起）
    content: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RequirementItem(Base):
    """从招标文件抽取的投标要求条目（规则引擎产物，可人工修正）。"""

    __tablename__ = "requirement_item"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("tender_project.id", ondelete="CASCADE"), index=True)
    file_id: Mapped[int | None] = mapped_column(ForeignKey("tender_file.id", ondelete="SET NULL"), index=True)
    item_no: Mapped[str] = mapped_column(String(32), default="")  # 条目编号，如 R001
    clause_nature: Mapped[str] = mapped_column(String(16), default="normal", index=True)
    # star带★ / star_inferred推断实质性 / normal普通
    category: Mapped[str] = mapped_column(String(16), default="tech", index=True)
    # qualification资质 / performance业绩 / finance财务 / tech技术 / formal形式 / score评分
    content: Mapped[str] = mapped_column(Text, default="")
    source_page: Mapped[int] = mapped_column(Integer, default=1)
    source_quote: Mapped[str] = mapped_column(Text, default="")  # 原文行
    judge_type: Mapped[str] = mapped_column(String(16), default="boolean")  # boolean/numeric/document
    judge_value: Mapped[str | None] = mapped_column(String(255), nullable=True)  # 数值型判定阈值
    law_citation: Mapped[str] = mapped_column(Text, default="")  # 关联法规（PRD F4 每条落库）
    confidence: Mapped[float] = mapped_column(Float, default=0.8)
    confirmed: Mapped[bool] = mapped_column(default=False, index=True)  # 人工确认
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CompanyCert(Base):
    """企业资质证书库。"""

    __tablename__ = "company_cert"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    owner_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)  # 归属人；NULL=历史无主共享数据
    cert_name: Mapped[str] = mapped_column(String(255), index=True)
    cert_level: Mapped[str] = mapped_column(String(64), default="")  # 等级：一级/二级/甲级...
    valid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    file_path: Mapped[str] = mapped_column(String(512), default="")  # 证书扫描件
    remark: Mapped[str] = mapped_column(String(512), default="")
    is_demo: Mapped[bool] = mapped_column(default=False)  # 演示数据显著标注（PRD §11）
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CompanyPerformance(Base):
    """企业业绩库。"""

    __tablename__ = "company_performance"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    owner_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)  # 归属人；NULL=历史无主共享数据
    project_name: Mapped[str] = mapped_column(String(255), index=True)
    contract_amount: Mapped[str] = mapped_column(String(64), default="")
    sign_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    acceptance: Mapped[bool] = mapped_column(default=False)  # 是否已验收
    file_path: Mapped[str] = mapped_column(String(512), default="")  # 合同/验收证明
    remark: Mapped[str] = mapped_column(String(512), default="")
    is_demo: Mapped[bool] = mapped_column(default=False)  # 演示数据显著标注（PRD §11）
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CheckResult(Base):
    """符合性自查结果（逐条要求判定，支持人工复核）。"""

    __tablename__ = "check_result"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("tender_project.id", ondelete="CASCADE"), index=True)
    requirement_id: Mapped[int] = mapped_column(ForeignKey("requirement_item.id"), index=True)
    verdict: Mapped[str] = mapped_column(String(16), default="insufficient", index=True)
    # pass符合 / partial部分符合 / fail不符合 / insufficient资料不足
    judge_path: Mapped[str] = mapped_column(String(16), default="calc")  # calc规则计算 / rag检索 / llm LLM判定 / human人工
    reason: Mapped[str] = mapped_column(Text, default="")
    tender_quote: Mapped[str] = mapped_column(Text, default="")  # 招标文件原文引用
    company_evidence: Mapped[str] = mapped_column(Text, default="")  # 企业资料证据
    law_citation: Mapped[str] = mapped_column(Text, default="")  # 法规依据
    tender_page: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 招标原文定位页码
    company_material: Mapped[str] = mapped_column(String(255), default="", server_default="")  # 企业侧证据材料定位
    citation_ok: Mapped[bool] = mapped_column(default=False)  # 双侧引用校验是否通过
    human_confirmed: Mapped[bool] = mapped_column(default=False, index=True)
    model_name: Mapped[str] = mapped_column(String(128), default="")  # 实际判定模型标识（PRD §11）
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CheckReport(Base):
    """符合性自查报告签发记录（PRD F6：报告人工确认签发）。"""

    __tablename__ = "check_report"
    __table_args__ = (UniqueConstraint("project_id", "version", name="uq_check_report_project_version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("tender_project.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    signed_by: Mapped[str] = mapped_column(String(64), default="")
    model_name: Mapped[str] = mapped_column(String(128), default="")  # 生成模型标识
    summary_json: Mapped[str] = mapped_column(Text, default="{}")
    results_json: Mapped[str] = mapped_column(Text, default="[]")
    note: Mapped[str] = mapped_column(String(255), default="")
    signed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ScoreModel(Base):
    """评分模型（一项目一版，覆盖式更新）。"""

    __tablename__ = "score_model"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("tender_project.id", ondelete="CASCADE"), unique=True)
    name: Mapped[str] = mapped_column(String(128), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    items: Mapped[list["ScoreItem"]] = relationship(back_populates="model", cascade="all, delete-orphan")


class ScoreItem(Base):
    """评分项（客观分带 rule_json 规则，主观分占位）。"""

    __tablename__ = "score_item"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    score_model_id: Mapped[int] = mapped_column(ForeignKey("score_model.id", ondelete="CASCADE"), index=True)
    item_name: Mapped[str] = mapped_column(String(128))
    max_score: Mapped[float] = mapped_column(Float, default=0)
    score_type: Mapped[str] = mapped_column(String(16), default="objective")  # objective/subjective
    rule_json: Mapped[str] = mapped_column(Text, default="{}")  # 客观规则，如 {"metric":"performance_count","threshold":3}
    score_type_extra: Mapped[str | None] = mapped_column(String(255), nullable=True)

    model: Mapped["ScoreModel"] = relationship(back_populates="items")


class ScoreCalc(Base):
    """评分测算结果（客观规则计算 + 主观占位）。"""

    __tablename__ = "score_calc"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    score_model_id: Mapped[int] = mapped_column(ForeignKey("score_model.id", ondelete="CASCADE"), index=True)
    total_min: Mapped[float] = mapped_column(Float, default=0)  # 预计得分
    total_max: Mapped[float] = mapped_column(Float, default=0)  # 满分
    detail_json: Mapped[str] = mapped_column(Text, default="[]")  # 逐项明细
    lost_points_json: Mapped[str] = mapped_column(Text, default="[]")  # 失分点与建议
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class PrecheckItem(Base):
    """废标风险检查清单（形式审查项）。"""

    __tablename__ = "precheck_item"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("tender_project.id", ondelete="CASCADE"), index=True)
    item_name: Mapped[str] = mapped_column(String(255))
    auto_check: Mapped[bool] = mapped_column(default=False)  # 是否可自动核对
    auto_result: Mapped[str | None] = mapped_column(String(16), nullable=True)  # pass/fail/unknown
    checked: Mapped[bool] = mapped_column(default=False, index=True)  # 人工已核对
    remark: Mapped[str] = mapped_column(String(512), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PrecheckConfirm(Base):
    """递交前检查确认单（PRD F8）：确认人/时间/未勾选数，作为可递交凭据。"""

    __tablename__ = "precheck_confirm"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("tender_project.id", ondelete="CASCADE"), index=True)
    confirmed_by: Mapped[str] = mapped_column(String(64), default="")
    total: Mapped[int] = mapped_column(Integer, default=0)
    unchecked: Mapped[int] = mapped_column(Integer, default=0)
    remark: Mapped[str] = mapped_column(String(512), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PrecheckPrice(Base):
    """报价大小写校验结果（F8 可程序化预检项）。"""

    __tablename__ = "precheck_price"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("tender_project.id", ondelete="CASCADE"), unique=True, index=True)
    amount: Mapped[float] = mapped_column(Float, default=0)
    amount_cn: Mapped[str] = mapped_column(String(255), default="")
    matched: Mapped[bool] = mapped_column(default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class BidDraft(Base):
    """标书应答草稿段落。"""

    __tablename__ = "bid_draft"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("tender_project.id", ondelete="CASCADE"), index=True)
    requirement_id: Mapped[int | None] = mapped_column(ForeignKey("requirement_item.id", ondelete="SET NULL"), index=True)
    content: Mapped[str] = mapped_column(Text, default="")
    version: Mapped[int] = mapped_column(Integer, default=1)
    source: Mapped[str] = mapped_column(String(16), default="template")  # template/llm/asset/finetune
    model_name: Mapped[str] = mapped_column(String(128), default="")  # 实际生成模型标识
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class BidDocVersion(Base):
    """标书组装签发版本（F11：签发后固化，供预览/导出/追溯）。"""

    __tablename__ = "bid_doc_version"
    __table_args__ = (UniqueConstraint("project_id", "version", name="uq_bid_doc_version_project_version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("tender_project.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    draft_version: Mapped[int] = mapped_column(Integer, default=1)  # 来源草稿版本
    status: Mapped[str] = mapped_column(String(16), default="signed")  # signed
    note: Mapped[str] = mapped_column(String(255), default="")
    model_name: Mapped[str] = mapped_column(String(128), default="")  # 生成模型标识（PRD §11 版本追溯）
    sections_json: Mapped[str] = mapped_column(Text, default="[]")
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AnswerAsset(Base):
    """历史标书应答资产库（可复用的应答段落）。"""

    __tablename__ = "answer_asset"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # 资产归属用户：新建资产一律落当前用户；NULL 仅表示历史无主资产（普通用户不可见，仅管理员可见/可管理）。
    owner_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(255), index=True)
    requirement_pattern: Mapped[str] = mapped_column(Text, default="")  # 适配的要求特征
    content: Mapped[str] = mapped_column(Text, default="")
    won: Mapped[bool] = mapped_column(default=False)  # 来源标是否中标
    tags: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AnswerAssetMeta(Base):
    """应答资产的中标归因维度（F10：按行业/金额/资质/策略统计中标率）。"""

    __tablename__ = "answer_asset_meta"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("answer_asset.id", ondelete="CASCADE"), unique=True, index=True)
    industry: Mapped[str] = mapped_column(String(64), default="")
    amount_wan: Mapped[float] = mapped_column(Float, default=0)  # 项目金额（万元）
    qualification: Mapped[str] = mapped_column(String(128), default="")
    strategy: Mapped[str] = mapped_column(String(64), default="")  # 应答策略标签


class LawDoc(Base):
    """法规条款库（废标/资质判定依据）。"""

    __tablename__ = "law_doc"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    law_name: Mapped[str] = mapped_column(String(255), index=True)
    article_no: Mapped[str] = mapped_column(String(32), default="")
    content: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AwardRecord(Base):
    """历史中标记录（竞对分析数据源）。"""

    __tablename__ = "award_record"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_name: Mapped[str] = mapped_column(String(255), index=True)
    winner_name: Mapped[str] = mapped_column(String(255), index=True)
    amount: Mapped[str] = mapped_column(String(64), default="")
    award_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    region: Mapped[str] = mapped_column(String(64), default="")
    industry: Mapped[str] = mapped_column(String(64), default="")
    is_demo: Mapped[bool] = mapped_column(default=False)  # 演示数据显著标注（PRD §11）
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ProjectTask(Base):
    """项目任务（补资质/补业绩等，含自动生成）。"""

    __tablename__ = "project_task"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("tender_project.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(255))
    assignee: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(16), default="todo", index=True)  # todo/doing/done
    source: Mapped[str] = mapped_column(String(16), default="manual")  # manual/auto
    manual_override: Mapped[bool] = mapped_column(default=False)  # 人工改过状态/负责人，自动同步不再覆盖
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SystemConfig(Base):
    """系统配置（KV，JSON 值）。"""

    __tablename__ = "system_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    value_json: Mapped[str] = mapped_column(Text, default="null")


class ScoreScenario(Base):
    """评分测算多方案对比（不同报价/联合体策略下的得分模拟，PRD F7）。"""

    __tablename__ = "score_scenario"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("tender_project.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(128))
    base_calc_id: Mapped[int] = mapped_column(Integer, default=0)
    adjustments_json: Mapped[str] = mapped_column(Text, default="[]")  # [{item_name, delta}]
    detail_json: Mapped[str] = mapped_column(Text, default="[]")  # 调整后逐项明细
    total: Mapped[float] = mapped_column(Float, default=0.0)
    total_max: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RequirementConflict(Base):
    """要求冲突检测结果（PRD F4 P2）：同主题不同数值/口径矛盾，附澄清问题。"""

    __tablename__ = "requirement_conflict"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("tender_project.id", ondelete="CASCADE"), index=True)
    topic: Mapped[str] = mapped_column(String(64), index=True)  # 工期/质保期/保证金比例...
    values_json: Mapped[str] = mapped_column(Text, default="[]")  # [{item_no, value, content, item_id}]
    question: Mapped[str] = mapped_column(Text, default="")  # 生成给招标人的澄清问题
    source: Mapped[str] = mapped_column(String(16), default="rule")  # rule/llm
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class N8nWebhookLog(Base):
    """n8n webhook 推送日志（PRD 系统表 n8n_webhook_log）。"""

    __tablename__ = "n8n_webhook_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event: Mapped[str] = mapped_column(String(64), index=True)
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    status_code: Mapped[int] = mapped_column(Integer, default=0)
    success: Mapped[bool] = mapped_column(Boolean, default=False)
    response_summary: Mapped[str] = mapped_column(Text, default="")
    elapsed_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class McpToolLog(Base):
    """MCP 工具调用审计（工具名/参数/结果摘要/耗时）。"""

    __tablename__ = "mcp_tool_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True, default=0)
    server_name: Mapped[str] = mapped_column(String(64))  # filesystem/mysql/mock-credit-api
    tool_name: Mapped[str] = mapped_column(String(64), index=True)
    args_json: Mapped[str] = mapped_column(Text, default="{}")
    result_summary: Mapped[str] = mapped_column(Text, default="")
    elapsed_ms: Mapped[int] = mapped_column(Integer, default=0)
    success: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RealEvalItem(Base):
    """真实招标文件评测集的待标注/已标注条目（PRD F18 真实数据闭环）。"""

    __tablename__ = "real_eval_item"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    item_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)  # tender-0001
    category: Mapped[str] = mapped_column(String(16), index=True)
    content: Mapped[str] = mapped_column(Text)
    section: Mapped[str] = mapped_column(String(64), default="")
    source_doc_id: Mapped[int] = mapped_column(Integer, default=0, index=True)
    source_title: Mapped[str] = mapped_column(String(512), default="")
    source_url: Mapped[str] = mapped_column(String(512), default="")
    tender_file: Mapped[str] = mapped_column(String(512), default="")
    page_start: Mapped[int] = mapped_column(Integer, default=0)
    page_end: Mapped[int] = mapped_column(Integer, default=0)
    nature: Mapped[str] = mapped_column(String(16), default="normal")  # star/normal
    expected: Mapped[str] = mapped_column(String(16), default="", index=True)  # pass/partial/fail/insufficient
    materials: Mapped[str] = mapped_column(Text, default="")  # 标注时补充的企业资料面
    label_status: Mapped[str] = mapped_column(String(16), default="pending", index=True)  # pending/ai_draft/human
    annotator: Mapped[str] = mapped_column(String(64), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class CompanyProfile(Base):
    """企业基本信息与财务画像（PRD F5：财务与基本信息）。单行覆盖式更新。"""

    __tablename__ = "company_profile"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    company_name: Mapped[str] = mapped_column(String(255), default="")
    credit_code: Mapped[str] = mapped_column(String(64), default="")  # 统一社会信用代码
    legal_person: Mapped[str] = mapped_column(String(64), default="")
    registered_capital: Mapped[str] = mapped_column(String(64), default="")  # 原文表述，如 5000万元
    established_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    address: Mapped[str] = mapped_column(String(255), default="")
    employees: Mapped[int] = mapped_column(Integer, default=0)
    revenue_last_year: Mapped[str] = mapped_column(String(64), default="")  # 上年营业收入
    total_assets: Mapped[str] = mapped_column(String(64), default="")
    bank_credit: Mapped[str] = mapped_column(String(128), default="")
    remark: Mapped[str] = mapped_column(String(512), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class CompanyStaffCert(Base):
    """企业人员证书库（PRD F5：人员证书）。"""

    __tablename__ = "company_staff_cert"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    owner_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)  # 归属人；NULL=历史无主共享数据
    staff_name: Mapped[str] = mapped_column(String(64), index=True)
    cert_name: Mapped[str] = mapped_column(String(255), index=True)
    cert_no: Mapped[str] = mapped_column(String(128), default="")
    valid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    file_path: Mapped[str] = mapped_column(String(512), default="")
    remark: Mapped[str] = mapped_column(String(512), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CompanyMaterialFile(Base):
    """企业通用材料文件（PRD F5：营业执照/财务/纳税/社保等）。"""

    __tablename__ = "company_material_file"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    file_name: Mapped[str] = mapped_column(String(255), index=True)
    material_type: Mapped[str] = mapped_column(String(32), default="other", index=True)  # basic/finance/tax/social/other
    file_path: Mapped[str] = mapped_column(String(512), default="")
    remark: Mapped[str] = mapped_column(String(512), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MaterialChapterBinding(Base):
    """材料-章节绑定：导入文件经 AI 识别归类后，人工确认才填入标书对应章节。

    AI 只生成 pending 建议（章节归属/摘要/置信度），绝不直接落进签发快照；
    人工 confirm 后状态转 confirmed，标书组装只读取 confirmed 绑定。
    归属维度：project_id + owner_id（项目归属人），禁止跨租户读写。
    """

    __tablename__ = "material_chapter_binding"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(Integer, index=True)
    owner_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    material_id: Mapped[int] = mapped_column(Integer, index=True)  # -> company_material_file.id
    file_name: Mapped[str] = mapped_column(String(255), default="")
    file_path: Mapped[str] = mapped_column(String(512), default="")
    chapter_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chapter_title: Mapped[str] = mapped_column(String(255), default="")
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)  # pending/confirmed/rejected
    match_source: Mapped[str] = mapped_column(String(16), default="rule")  # rule/ai/manual
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    summary: Mapped[str] = mapped_column(Text, default="")  # 材料内容摘要（人工核对用）
    note: Mapped[str] = mapped_column(String(512), default="")  # 识别理由/人工备注
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (UniqueConstraint("project_id", "material_id", name="uq_material_binding_project"),)
