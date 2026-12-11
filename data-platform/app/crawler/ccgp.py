"""中国政府采购网（CCGP）公开搜索列表适配器。

搜索入口：http://search.ccgp.gov.cn/bxsearch（公开列表页）
解析目标：标题/原文链接/发布日期/地区，容错解析（站点改版时不至于全挂）。
说明：search 子域有频控，需先访问首页预热会话；详情页无附件（招标文件在各地方平台）。
"""
import re
from datetime import datetime

import httpx
from bs4 import BeautifulSoup

from app.core.config import get_settings
from app.crawler.base import (
    BaseAdapter,
    CrawledItem,
    DEFAULT_TIMEOUT,
    DEFAULT_UA,
    DetailPage,
    parse_detail_html,
    register,
)

_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
_REGION_RE = re.compile(r"地区[:：]\s*([\u4e00-\u9fa5]{2,10})")
_HEADERS = {
    "User-Agent": DEFAULT_UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Accept-Encoding": "gzip, deflate",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
    "Referer": "http://www.ccgp.gov.cn/",
}


@register
class CcgpAdapter(BaseAdapter):
    code = "ccgp"
    name = "中国政府采购网"
    base_url = "http://www.ccgp.gov.cn"
    note = "财政部指定政府采购信息发布媒体，公开列表页可检索；附件需到地方平台下载"

    def __init__(self):
        self._client: httpx.Client | None = None
        self._warmed = False

    def _get_client(self, timeout: float) -> httpx.Client:
        """复用会话并预热首页；强制 IPv4/可选代理，预热失败不阻断搜索。"""
        settings = get_settings()
        if self._client is None:
            transport = httpx.HTTPTransport(
                local_address="0.0.0.0" if settings.CRAWLER_FORCE_IPV4 else None,
                proxy=settings.CRAWLER_PROXY or None,
                retries=1,
            )
            self._client = httpx.Client(
                headers=_HEADERS,
                follow_redirects=True,
                trust_env=False,
                transport=transport,
            )
        if not self._warmed:
            try:
                # 首页可能返回 403/WAF，仅用于建立会话；失败不应导致搜索直接超时
                self._client.get(self.base_url + "/", timeout=min(timeout, 5.0))
            except Exception:  # noqa: BLE001 预热失败继续尝试搜索
                pass
            self._warmed = True
        return self._client

    def validate_opts(self, **opts) -> str | None:
        bid_type = str(opts.get("bid_type", "0"))
        if not bid_type.isdigit():
            return "bid_type 需为数字（0=全部，1=招标公告）"
        return None

    def fetch(
        self, keyword: str, page: int, timeout: float = DEFAULT_TIMEOUT, **opts
    ) -> list[CrawledItem]:
        url = "http://search.ccgp.gov.cn/bxsearch"
        params = {
            "searchtype": "1",
            "page_index": max(1, page),
            "bidSort": "0",
            "pinMu": "0",
            "bidType": str(opts.get("bid_type", "0")),
            "kw": keyword,
        }
        resp = self._get_client(timeout).get(url, params=params, timeout=timeout)
        resp.raise_for_status()
        if "频繁访问" in resp.text:
            self._warmed = False
            raise RuntimeError(
                "中国政府采购网返回反爬校验页（当前出口 IP 访问过于频繁）。"
                "请等待一段时间后重试、降低抓取频率，或配置 CRAWLER_PROXY 更换出口 IP；"
                "也可改用「自定义列表页」数据源 / 浏览器下载 Excel 后用公告导入功能。"
            )
        return self.parse_html(resp.text)

    def fetch_detail(self, url: str, timeout: float = DEFAULT_TIMEOUT) -> DetailPage:
        if not url:
            return DetailPage()
        resp = self._get_client(timeout).get(url, timeout=timeout)
        resp.raise_for_status()
        html = resp.content.decode("utf-8", errors="ignore")
        return parse_detail_html(html, base_url=str(resp.url))

    def parse_html(self, html: str) -> list[CrawledItem]:
        """容错解析搜索结果列表。"""
        soup = BeautifulSoup(html, "html.parser")
        items: list[CrawledItem] = []
        ul = soup.find("ul", class_="vT-srch-result-list-bid")
        lis = ul.find_all("li") if ul else soup.select("li a[href*='ccgp.gov.cn']")
        for li in lis:
            a = li.find("a", href=True) if li.name == "li" else li
            if a is None:
                continue
            title = a.get_text(strip=True)
            href = a.get("href", "").strip()
            if not title or not href:
                continue
            text = li.get_text(" ", strip=True) if li.name == "li" else ""
            m = _DATE_RE.search(text)
            publish_date = None
            if m:
                try:
                    publish_date = datetime.strptime(m.group(1), "%Y-%m-%d").date()
                except ValueError:
                    publish_date = None
            r = _REGION_RE.search(text)
            items.append(
                CrawledItem(
                    title=title[:250],
                    source_url=href,
                    source=self.name,
                    region=r.group(1) if r else "",
                    publish_date=publish_date,
                    summary=text[:300],
                )
            )
        return items
