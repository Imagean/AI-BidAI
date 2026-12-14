"""model-gateway 全局配置。"""
from functools import lru_cache

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    APP_NAME: str = "model-gateway"
    APP_ENV: str = "dev"
    # LLM API（OpenAI 兼容协议，默认 DeepSeek；为空则走确定性 stub）
    LLM_API_KEY: str = ""
    LLM_BASE_URL: str = "https://api.deepseek.com/v1"
    LLM_MODEL: str = "deepseek-chat"
    LLM_TIMEOUT_SECONDS: float = 60.0
    # 本地微调模型（OpenAI 兼容服务，如 vLLM/Ollama）
    LOCAL_LLM_BASE_URL: str = "http://127.0.0.1:8005/v1"
    LOCAL_LLM_MODEL: str = "qwen2.5-7b-bidstyle"
    LOCAL_LLM_API_KEY: str = "local"
    # 统一 Embedding 入口：本地 sentence-transformers 模型（为空或测试环境时回退 API/stub）
    LOCAL_EMBEDDING_MODEL: str = "BAAI/bge-small-zh-v1.5"
    # 服务级鉴权：非空时要求请求头 X-API-Key 匹配（/health 豁免）
    GATEWAY_API_KEY: str = ""
    DATABASE_URL: str = "sqlite:///./gateway.db"
    # 成本核算（元/千 token），默认按 DeepSeek 公开价：输入 2 元/百万、输出 8 元/百万
    LLM_PRICE_INPUT_PER_1K: float = 0.002
    LLM_PRICE_OUTPUT_PER_1K: float = 0.008

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}


@lru_cache
def get_settings() -> Settings:
    return Settings()
