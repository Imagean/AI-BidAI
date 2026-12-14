"""eval-platform 全局配置。"""
from functools import lru_cache

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    APP_NAME: str = "eval-platform"
    APP_ENV: str = "dev"
    DATABASE_URL: str = "sqlite:///./eval.db"
    # 服务级鉴权：非空时要求请求头 X-API-Key 匹配（/health 豁免）
    EVAL_API_KEY: str = ""

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}


@lru_cache
def get_settings() -> Settings:
    return Settings()
