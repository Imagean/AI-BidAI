"""data-platform 全局配置。"""
from functools import lru_cache

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    APP_NAME: str = "data-platform"
    APP_ENV: str = "dev"
    # 与 bid-app 共享同一业务库；本地默认指向 bid-app/bid.db（容器内由 DATABASE_URL 覆盖）
    DATABASE_URL: str = "sqlite:///../bid-app/bid.db"
    STORAGE_DIR: str = "./storage"
    # 爬虫网络：可选 HTTP 代理（如 http://127.0.0.1:7890），用于绕过目标站点 IP 频控
    CRAWLER_PROXY: str = ""
    # Windows 上优先 IPv4，避免不可达的 IPv6 导致连接超时
    CRAWLER_FORCE_IPV4: bool = True

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}


@lru_cache
def get_settings() -> Settings:
    return Settings()
