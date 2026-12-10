"""爬虫适配器基类与注册表。

设计：每个公开平台一个 Adapter，实现 fetch(keyword, page) -> list[CrawledItem]。
统一礼貌抓取：每次请求间 sleep(rate_limit)，带常规 UA，仅抓公开列表页与详情页。
"""
import re
import time
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
DEFAULT_TIMEOUT = 15.0

# 招标文件常见附件后缀（下载后由解析环节处理）
ATTACHMENT_EXT_RE = re.compile(r"\.(pdf|docx?|xlsx?|zip|rar|wps|ofd)(\?|$)", re.IGNORECASE)


@dataclass
class CrawledItem:
    """解析后的公告条目（入库前的中间结构）。"""

    title: str
    source_url: str = ""
    source: str = ""  # 站点名（中文）
    region: str = ""
    budget: str = ""
    publish_date: date | None = None
    deadline: date | None = None
    summary: str = ""


@dataclass
class DetailPage:
    """公告详情：正文文本 + 附件列表（附件名为展示名，URL 已补全为绝对地址）。"""

    text: str = ""
    attachments: list[tuple[str, str]] = field(default_factory=list)


def parse_detail_html(html: str, base_url: str = "") -> DetailPage:
    """通用详情页解析：去脚本/样式后取正文，并抽取可下载附件链接。"""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = soup.get_text(" ", strip=True)
    attachments: list[tuple[str, str]] = []
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        href = urljoin(base_url, a["href"].strip())
        parsed = urlparse(href)
        if parsed.scheme not in ("http", "https") or not ATTACHMENT_EXT_RE.search(parsed.path):
            continue
        if href in seen:
            continue
        seen.add(href)
        name = a.get_text(" ", strip=True) or parsed.path.rsplit("/", 1)[-1]
        attachments.append((name[:120], href))
    return DetailPage(text=text, attachments=attachments)


class BaseAdapter:
    """站点适配器接口。opts 传站点特定参数（如自定义列表页 URL）。"""

    code: str = ""
    name: str = ""
    base_url: str = ""
    note: str = ""

    def fetch(self, keyword: str, page: int, timeout: float = DEFAULT_TIMEOUT, **opts) -> list[CrawledItem]:
        raise NotImplementedError

    def fetch_detail(self, url: str, timeout: float = DEFAULT_TIMEOUT) -> DetailPage:
        """抓取公告详情页（默认通用实现，站点可覆写以复用会话/反爬处理）。"""
        if not url:
            return DetailPage()
        resp = httpx.get(
            url,
            headers={"User-Agent": DEFAULT_UA, "Accept-Language": "zh-CN,zh;q=0.9"},
            timeout=timeout,
            follow_redirects=True,
        )
        resp.raise_for_status()
        html = resp.content.decode("utf-8", errors="ignore")
        return parse_detail_html(html, base_url=str(resp.url))

    def validate_opts(self, **opts) -> str | None:
        """校验适配器所需参数，返回错误信息或 None。默认无额外参数。"""
        return None


# 适配器注册表：新增站点 = 新写一个 Adapter 子类 + register
_REGISTRY: dict[str, type[BaseAdapter]] = {}


def register(cls: type[BaseAdapter]) -> type[BaseAdapter]:
    _REGISTRY[cls.code] = cls
    return cls


def get_adapter(code: str) -> BaseAdapter:
    cls = _REGISTRY.get(code)
    if cls is None:
        raise KeyError(f"不支持的数据源: {code}，可用: {list(_REGISTRY)}")
    return cls()


def list_adapters() -> list[dict]:
    return [
        {"code": c.code, "name": c.name, "base_url": c.base_url, "note": c.note}
        for c in _REGISTRY.values()
    ]


def polite_sleep(seconds: float):
    time.sleep(seconds)
