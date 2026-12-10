"""data-platform 主入口：健康检查 + 公告爬取接口。"""
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.api.governance import router as governance_router
from app.api.processing import router as processing_router
from app.crawler.base import list_adapters
from app.crawler import service as crawler_service  # noqa: F401 确保适配器注册
from app.crawler.ccgp import CcgpAdapter  # noqa: F401
from app.crawler.ggzy import GgzyAdapter  # noqa: F401
from app.crawler.generic import GenericAdapter  # noqa: F401

settings = get_settings()
app = FastAPI(title="智标 BidAI - 数据中台", version="0.1.0")
app.include_router(governance_router)
app.include_router(processing_router)


@app.get("/health")
def health():
    return {"status": "ok", "service": "data-platform", "modules": ["采集", "清洗", "处理", "存储", "加工", "治理", "数据集导出"]}


# ---------- 公告爬取（可插拔数据源） ----------
class CrawlRequest(BaseModel):
    source: str = Field(description="数据源代码，见 GET /crawl/sources")
    keyword: str = Field(min_length=1, max_length=64)
    pages: int = Field(default=1, ge=1, le=10)
    rate_limit_seconds: float = Field(default=2.0, ge=0.5, le=10.0)
    with_detail: bool = Field(default=False, description="是否抓取公告详情页并保存正文")
    download_files: bool = Field(default=False, description="是否下载详情页附件（PDF/DOC 等）")
    max_files_per_item: int = Field(default=2, ge=0, le=5, description="每条公告最多下载附件数")
    exclude_keywords: list[str] = Field(default_factory=list, description="标题含这些词的公告跳过（如结果公告）")
    extra: dict = Field(default_factory=dict, description="站点特定参数，如自定义列表页 {list_url}")


@app.get("/crawl/sources")
def crawl_sources():
    """列出可爬取的公开平台（用户由此选择站点）。"""
    return {"code": 0, "message": "ok", "data": list_adapters()}


@app.post("/crawl/run")
def crawl_run(body: CrawlRequest):
    try:
        result = crawler_service.run_crawl(
            source_code=body.source,
            keyword=body.keyword.strip(),
            pages=body.pages,
            rate_limit_seconds=body.rate_limit_seconds,
            with_detail=body.with_detail,
            download_files=body.download_files,
            max_files_per_item=body.max_files_per_item,
            exclude_keywords=body.exclude_keywords,
            **body.extra,
        )
    except KeyError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "message": "ok", "data": result}
