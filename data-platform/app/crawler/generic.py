"""自定义列表页适配器：用户填任意公开公告列表页 URL，通用解析公告链接。

设计目标：无需为每个省级平台写专门适配器，覆盖"用户自己选择可爬取网站"的场景。
解析策略（通用且保守）：
1. 抽取页面所有 <a> 链接，保留标题>=10字、指向同域或 gov.cn 的链接；
2. 从链接周边文本提取日期（发布时间）；
3. 用关键词过滤标题（keyword 非空时）。
"""
import re
from datetime import datetime
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from app.crawler.base import BaseAdapter, CrawledItem, DEFAULT_TIMEOUT, DEFAULT_UA, register

_DATE_RE = re.compile(r"(\d{4}[-/年]\d{1,2}[-/月]\d{1,2})")
_NOISE_RE = re.compile(r"ICP备|版权所有|Copyright|备案号|网站地图|登录|注册|联系我|友情链接")


def _parse_date(text: str):
    m = _DATE_RE.search(text)
    if not m:
        return None
    s = m.group(1).replace("年", "-").replace("月", "-").replace("/", "-")
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return None


@register
class GenericAdapter(BaseAdapter):
    code = "custom"
    name = "自定义列表页"
    base_url = ""
    note = "填入任意公开公告列表页URL（如省级公共资源交易中心），通用解析公告链接"

    def validate_opts(self, **opts) -> str | None:
        list_url = str(opts.get("list_url", "")).strip()
        parsed = urlparse(list_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return "自定义列表页需要提供有效的 http(s) URL（extra.list_url）"
        return None

    def fetch(self, keyword: str, page: int, timeout: float = DEFAULT_TIMEOUT, **opts) -> list[CrawledItem]:
        list_url = str(opts.get("list_url", "")).strip()
        # 分页约定：URL 含 {page} 占位符则替换，否则第2页起报错提示
        if "{page}" in list_url:
            target = list_url.replace("{page}", str(page))
        elif page == 1:
            target = list_url
        else:
            raise ValueError("该列表页URL不含 {page} 占位符，仅支持第1页；如需翻页请在URL中加入 {page}")
        resp = httpx.get(
            target,
            headers={"User-Agent": DEFAULT_UA},
            timeout=timeout,
            follow_redirects=True,
        )
        resp.raise_for_status()
        return self.parse_html(resp.text, base_url=target, keyword=keyword)

    def parse_html(self, html: str, base_url: str = "", keyword: str = "") -> list[CrawledItem]:
        soup = BeautifulSoup(html, "html.parser")
        base_domain = urlparse(base_url).netloc if base_url else ""
        seen, items = set(), []
        for a in soup.find_all("a", href=True):
            title = a.get_text(" ", strip=True)
            if len(title) < 10:  # 过滤导航/短链接
                continue
            if _NOISE_RE.search(title):  # 过滤页脚/备案等噪音
                continue
            if keyword and keyword not in title:
                continue
            href = urljoin(base_url or "", a["href"].strip())
            parsed = urlparse(href)
            if parsed.scheme not in ("http", "https"):
                continue
            # 仅接受同域或 .gov.cn 后缀链接，避免爬出站外噪音
            if not (parsed.netloc == base_domain or parsed.netloc.endswith(".gov.cn")):
                continue
            if title in seen:
                continue
            seen.add(title)
            context = a.find_parent().get_text(" ", strip=True) if a.find_parent() else title
            items.append(
                CrawledItem(
                    title=title[:250],
                    source_url=href,
                    source="自定义列表页",
                    region="",
                    publish_date=_parse_date(context or title),
                    summary=(context or title)[:300],
                )
            )
        return items
