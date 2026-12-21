"""投标智能分析 API（按域拆分为多个子模块）。

子模块：files（文件与要求抽取）、review（快评）、company（企业资料库）、
selfcheck（符合性自查）、scoring（评分测算）、precheck（废标检查）、
drafts（标书组装）、assets（历史资产）、laws（法规与问答）、
competitors（竞对分析）、agent（投标助手）、tasks（任务与配置）。

规则引擎优先（不依赖 LLM）；配置了 LLM_API_KEY 时尝试调用 model-gateway 增强，失败静默回退规则版。
"""
from fastapi import APIRouter

from app.api.bidding import (
    agent,
    assets,
    company,
    competitors,
    drafts,
    files,
    laws,
    materials,
    precheck,
    review,
    scoring,
    selfcheck,
    tasks,
)

router = APIRouter()
for _module in (
    files,
    review,
    company,
    selfcheck,
    scoring,
    precheck,
    drafts,
    assets,
    materials,
    laws,
    competitors,
    agent,
    tasks,
):
    router.include_router(_module.router, prefix="/api")

__all__ = ["router"]
