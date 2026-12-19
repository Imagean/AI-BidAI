"""全局配置：从环境变量读取，本地开发默认 SQLite，容器内用 MySQL。"""
from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings

# 存储目录基准固定为 bid-app 项目根（config.py 位于 app/core/ 下，向上三级），与进程 CWD 解耦：
# API 进程与 MCP stdio 独立进程 CWD 可能不同，若配置相对路径会导致两边解析不一致。
_PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    APP_NAME: str = "bid-app"
    APP_ENV: str = "dev"  # dev / test / prod
    # 本地默认 SQLite，容器内通过环境变量切换 MySQL
    DATABASE_URL: str = "sqlite:///./bid.db"
    REDIS_URL: str = "redis://localhost:6379/0"
    # JWT
    JWT_SECRET: str = "dev-secret-change-me"
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRE_MINUTES: int = 12 * 60
    # 初始种子管理员（首次启动自动创建；生产环境必须通过环境变量覆盖密码）
    SEED_ADMIN_USER: str = "admin"
    SEED_ADMIN_PASSWORD: str = "admin123"
    # 允许跨域的前端源，逗号分隔；生产环境禁止使用 *
    CORS_ORIGINS: str = "http://localhost:5173,http://127.0.0.1:5173"
    # 上传文件存储目录（公告/招标文件等）
    STORAGE_DIR: str = "./storage"
    # LLM 增强可选：配置了 LLM_API_KEY 时通过 model-gateway 调用，失败静默回退规则引擎
    LLM_API_KEY: str = ""
    LLM_GATEWAY_URL: str = "http://127.0.0.1:8004/llm/chat"
    # model-gateway 服务级鉴权（与网关 GATEWAY_API_KEY 一致；为空表示未启用）
    GATEWAY_API_KEY: str = ""
    # Chroma 向量库：CHROMA_URL（HTTP 服务，docker-compose）优先；为空时用本地持久化目录；
    # CHROMA_PATH=":ephemeral:" 时用内存模式（测试）。均不可用时 RAG 静默降级。
    CHROMA_URL: str = ""
    CHROMA_PATH: str = "./chroma_data"
    # Embedding 统一网关入口（PRD/架构：由 model-gateway 统一提供向量化，失败回退本地模型）
    EMBEDDING_GATEWAY_URL: str = "http://127.0.0.1:8004/embeddings"
    EMBEDDING_GATEWAY_TIMEOUT: float = 30.0
    # 本地兜底 Embedding 模型（sentence-transformers）；为空时用内置确定性 HashEmbedding 保底
    EMBEDDING_MODEL: str = "BAAI/bge-small-zh-v1.5"
    # 可选：CrossEncoder 重排模型（如 BAAI/bge-reranker-base）；为空时关闭重排
    RERANK_MODEL: str = ""
    # 扫描版招标文件解析时是否调用 OCR（EasyOCR 不可用时自动跳过）
    TENDER_OCR_ENABLED: bool = True
    # n8n 自动化（PRD 集成层）：配置 webhook 后推送解析完成/自查完成/截止提醒/周报事件
    N8N_WEBHOOK_URL: str = ""
    # MCP stdio 服务端归属：配置后优先于客户端 owner_id 参数；为空需客户端显式传 owner_id
    MCP_OWNER_ID: str = ""

    @field_validator("STORAGE_DIR", mode="after")
    @classmethod
    def _abs_storage_dir(cls, value: str) -> str:
        """相对 STORAGE_DIR 解析为项目根下的绝对路径，消除跨进程 CWD 差异。"""
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = _PROJECT_ROOT / path
        return str(path.resolve())

    @field_validator("CHROMA_PATH", mode="after")
    @classmethod
    def _abs_chroma_path(cls, value: str) -> str:
        """本地 Chroma 目录固定解析到项目根；`:ephemeral:` 内存模式保持不变。"""
        raw = (value or "").strip()
        if not raw or raw == ":ephemeral:":
            return raw
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = _PROJECT_ROOT / path
        return str(path.resolve())

    @field_validator("DATABASE_URL", mode="after")
    @classmethod
    def _abs_sqlite_url(cls, value: str) -> str:
        """相对 SQLite 文件路径固定到项目根（sqlite:// 内存库与绝对路径/JDBC 不变）。"""
        prefix = "sqlite:///"
        if not value.startswith(prefix):
            return value
        raw = value[len(prefix) :]
        if not raw or raw == ":memory:" or Path(raw).is_absolute() or raw.startswith("C:") or raw.startswith("c:"):
            return value
        resolved = (_PROJECT_ROOT / raw).resolve()
        return f"sqlite:///{resolved.as_posix()}"

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}


@lru_cache
def get_settings() -> Settings:
    return Settings()
