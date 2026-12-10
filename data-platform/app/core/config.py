"""data-platform 全局配置。"""
from functools import lru_cache

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    APP_NAME: str = "data-platform"
    APP_ENV: str = "dev"
    # 与 bid-app 共享同一业务库；本地默认指向 bid-app/bid.db（容器内由 DATABASE_URL 覆盖）
    DATABASE_URL: str = "sqlite:///../bid-app/bid.db"
    STORAGE_DIR: str = "./storage"

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}


@lru_cache
def get_settings() -> Settings:
    return Settings()
