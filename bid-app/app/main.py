"""bid-app 主应用入口。"""
import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.core.config import get_settings
from app.db.session import Base, SessionLocal, engine
from app.api import announcements, auth, bidding, business, company, conflict, integrations, notify, real_eval, tasks, users

settings = get_settings()
logger = logging.getLogger(settings.APP_NAME)

WEAK_JWT_SECRETS = {"", "dev-secret-change-me", "change-me-to-a-long-random-string"}
WEAK_ADMIN_PASSWORDS = {"", "admin123", "password"}


def cors_origins() -> list[str]:
    """解析 CORS_ORIGINS；生产环境禁止通配符。"""
    raw = (settings.CORS_ORIGINS or "").strip()
    if raw == "*":
        return ["*"]
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


def validate_prod_security() -> None:
    """生产环境启动前校验关键安全配置，避免弱密钥/弱密码/全开放 CORS 上线。"""
    if settings.APP_ENV != "prod":
        return
    problems = []
    if settings.JWT_SECRET in WEAK_JWT_SECRETS or len(settings.JWT_SECRET) < 32:
        problems.append("JWT_SECRET 需设置为至少 32 位随机字符串")
    if (
        settings.SEED_ADMIN_PASSWORD in WEAK_ADMIN_PASSWORDS
        or len(settings.SEED_ADMIN_PASSWORD) < 8
    ):
        problems.append("SEED_ADMIN_PASSWORD 需设置为至少 8 位且非默认密码")
    if "*" in cors_origins():
        problems.append("CORS_ORIGINS 不允许为 *")
    if problems:
        raise RuntimeError("生产环境安全配置不完整：" + "；".join(problems))


app = FastAPI(title="智标 BidAI - 主应用", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def startup():
    from app.models import bidding, job, tender, user  # noqa: F401 确保模型注册

    validate_prod_security()
    init_schema()
    seed_default_roles_admin()
    seed_law_docs()
    if settings.DATABASE_URL != "sqlite://":
        # 后台预热向量库与 Embedding 模型，避免重启后首个 RAG 请求等待十几秒
        import threading

        def _warm_rag() -> None:
            try:
                from app.rag.vector_store import _get_embed_fn, get_client

                if get_client() is not None:
                    # 触发一次真实向量化，连带预热 model-gateway 本地 Embedding 模型
                    _get_embed_fn()(["初始化预热"])
            except Exception:  # noqa: BLE001 RAG 不可用时静默降级
                pass

        threading.Thread(target=_warm_rag, name="rag-warmup", daemon=True).start()


def init_schema() -> None:
    """优先执行 Alembic 迁移；内存库（测试）直接 create_all；既有库自动 stamp 基线。

    旧版本数据库已用 create_all 建表、没有 alembic_version，直接 upgrade 会重复建表，
    因此检测到应用表存在而版本表缺失时先按当前模型幂等补齐缺列/唯一约束，再 stamp 到 head，
    避免直接 stamp 绕过后续迁移（如 h3 定位列、i4 唯一索引、j5 任务归属列）。
    """
    if settings.DATABASE_URL == "sqlite://":
        Base.metadata.create_all(bind=engine)
        return
    try:
        from alembic import command
        from alembic.config import Config as AlembicConfig
        from sqlalchemy import inspect

        base_dir = Path(__file__).resolve().parent.parent
        alembic_cfg = AlembicConfig(str(base_dir / "alembic.ini"))
        alembic_cfg.set_main_option("script_location", str(base_dir / "migrations"))
        with engine.connect() as conn:
            inspector = inspect(conn)
            has_version = inspector.has_table("alembic_version")
            has_app_tables = inspector.has_table("user") or inspector.has_table("tender_project")
        if has_app_tables and not has_version:
            from app.db.schema_sync import ensure_legacy_schema

            ensure_legacy_schema(engine)
            command.stamp(alembic_cfg, "head")
            logger.info("检测到既有数据库，已补齐结构并写入 Alembic 基线版本")
        else:
            command.upgrade(alembic_cfg, "head")
    except Exception as exc:  # noqa: BLE001 迁移失败回退建表，保证本地可启动
        logger.warning("Alembic 迁移失败，回退 create_all：%s", exc)
        Base.metadata.create_all(bind=engine)


SEED_LAWS = [
    (
        "《中华人民共和国招标投标法》",
        "第十八条",
        "招标人可以根据招标项目本身的要求，在招标公告或者投标邀请书中，要求潜在投标人提供有关资质证明文件和业绩情况，并对潜在投标人进行资格审查；国家对投标人的资格条件有规定的，依照其规定。招标人不得以不合理的条件限制或者排斥潜在投标人，不得对潜在投标人实行歧视待遇。（示例数据，以官方文本为准）",
    ),
    (
        "《中华人民共和国招标投标法》",
        "第二十六条",
        "投标人应当具备承担招标项目的能力；国家有关规定对投标人资格条件或者招标文件对投标人资格条件有规定的，投标人应当具备规定的资格条件。（示例数据，以官方文本为准）",
    ),
    (
        "《中华人民共和国招标投标法》",
        "第三十三条",
        "投标人不得以低于成本的报价竞标，也不得以他人名义投标或者以其他方式弄虚作假，骗取中标。（示例数据，以官方文本为准）",
    ),
    (
        "《中华人民共和国招标投标法实施条例》",
        "第五十一条",
        "有下列情形之一的，评标委员会应当否决其投标：投标文件未经投标单位盖章和单位负责人签字；投标联合体没有提交共同投标协议；投标人不符合国家或者招标文件规定的资格条件；同一投标人提交两个以上不同的投标文件或者投标报价；投标报价低于成本或者高于招标文件设定的最高投标限价；投标文件没有对招标文件的实质性要求和条件作出响应。（示例数据，以官方文本为准）",
    ),
    (
        "《中华人民共和国政府采购法》",
        "第二十二条",
        "供应商参加政府采购活动应当具备下列条件：具有独立承担民事责任的能力；具有良好的商业信誉和健全的财务会计制度；具有履行合同所必需的设备和专业技术能力；有依法缴纳税收和社会保障资金的良好记录；参加政府采购活动前三年内，在经营活动中没有重大违法记录；法律、行政法规规定的其他条件。（示例数据，以官方文本为准）",
    ),
]


def seed_law_docs():
    """首次启动：法规库为空时写入常见条款示例。"""
    from app.models.bidding import LawDoc

    db = SessionLocal()
    try:
        if db.query(LawDoc).count() == 0:
            rows = [LawDoc(law_name=law_name, article_no=article_no, content=content) for law_name, article_no, content in SEED_LAWS]
            db.add_all(rows)
            db.commit()
            from app.services.rag_sync import sync_law_row as _sync_law_row

            for row in rows:
                _sync_law_row(row.id, row.law_name, row.article_no, row.content)
            logger.info("已写入法规库示例数据 %d 条", len(SEED_LAWS))
    finally:
        db.close()


def seed_default_roles_admin():
    """首次启动：初始化角色与默认管理员。"""
    from app.core.security import hash_password
    from app.models.user import Role, User, UserRole

    db = SessionLocal()
    try:
        for code, name in [("admin", "管理员"), ("bidder", "投标专员")]:
            if not db.query(Role).filter(Role.code == code).first():
                db.add(Role(code=code, name=name))
        db.commit()
        if not db.query(User).filter(User.username == settings.SEED_ADMIN_USER).first():
            admin = User(
                username=settings.SEED_ADMIN_USER,
                password_hash=hash_password(settings.SEED_ADMIN_PASSWORD),
                display_name="系统管理员",
            )
            role = db.query(Role).filter(Role.code == "admin").first()
            admin.roles.append(UserRole(role_id=role.id))
            db.add(admin)
            db.commit()
            logger.info("已创建默认管理员 %s", settings.SEED_ADMIN_USER)
    finally:
        db.close()


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.exception("unhandled error: %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"code": 500, "message": "服务内部错误", "data": None})


app.include_router(auth.router)
app.include_router(users.router)
app.include_router(business.router)
app.include_router(announcements.router)
app.include_router(bidding.router)
app.include_router(notify.router)
app.include_router(conflict.router)
app.include_router(integrations.router)
app.include_router(real_eval.router)
app.include_router(company.router)
app.include_router(tasks.router)


@app.get("/health")
def health():
    return {"status": "ok", "service": settings.APP_NAME, "env": settings.APP_ENV}
