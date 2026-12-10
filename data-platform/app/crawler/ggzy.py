"""全国公共资源交易平台（GGZY）适配器。

搜索入口：http://deal.ggzy.gov.cn/ds/deal/dealList_find.jsp（POST，返回JSON列表）
响应结构可能调整，解析按"键名模糊匹配"容错处理。
"""
import httpx

from app.crawler.base import BaseAdapter, CrawledItem, DEFAULT_UA, register
from datetime import datetime

_KEY_TITLE = ("title", "element_title", "ELEMENT_TITLE", "name")
_KEY_URL = ("url", "element_url", "ELEMENT_URL", "link")
_KEY_DATE = ("date", "time", "element_date", "ELEMENT_DATE", "publishdate")
_KEY_REGION = ("region", "district", "platformname", "PLATFORM_NAME", "areaname")


def _pick(item: dict, keys: tuple[str, ...]):
    for k in keys:
        v = item.get(k)
        if v:
            return v
    # 大小写不敏感兜底
    lower = {str(kk).lower(): vv for kk, vv in item.items()}
    for k in keys:
        v = lower.get(k.lower())
        if v:
            return v
    return None


@register
class GgzyAdapter(BaseAdapter):
    code = "ggzy"
    name = "全国公共资源交易平台"
    base_url = "http://deal.ggzy.gov.cn"
    note = "国家公共资源交易服务平台，聚合各省级交易公告"

    def fetch(self, keyword: str, page: int, timeout: float = 15.0) -> list[CrawledItem]:
        resp = httpx.post(
            "http://deal.ggzy.gov.cn/ds/deal/dealList_find.jsp",
            data={
                "TIMEBEGIN_SHOW": "",
                "TIMEEND_SHOW": "",
                "SRC_TIME_BEGIN": "",
                "SRC_TIME_END": "",
                "TIMEBEGIN": "",
                "TIMEEND": "",
                "SRC_TIME": "",
                "PAGENUMBER": max(1, page),
                "sourcetype": "1",
                "INDUSTRYTYPE": "",
                "DISTRICT": "",
                "KEYWORD": keyword,
                "SEARCHTYPE": "",
            },
            headers={"User-Agent": DEFAULT_UA, "Referer": "http://deal.ggzy.gov.cn/ds/deal/dealList_find.jsp"},
            timeout=timeout,
            follow_redirects=True,
        )
        resp.raise_for_status()
        return self.parse_json(resp.json())

    def parse_json(self, payload) -> list[CrawledItem]:
        """容忍多种JSON包装结构：data 为 list，或 data.list / data.rows。"""
        data = payload.get("data") if isinstance(payload, dict) else payload
        if isinstance(data, dict):
            data = data.get("list") or data.get("rows") or data.get("records") or []
        items: list[CrawledItem] = []
        for raw in data or []:
            if not isinstance(raw, dict):
                continue
            title = _pick(raw, _KEY_TITLE)
            url = _pick(raw, _KEY_URL)
            if not title:
                continue
            dt_raw = _pick(raw, _KEY_DATE)
            publish_date = None
            if dt_raw:
                text = str(dt_raw)
                for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d"):
                    try:
                        publish_date = datetime.strptime(text[:19], fmt).date()
                        break
                    except ValueError:
                        continue
            items.append(
                CrawledItem(
                    title=str(title).strip()[:250],
                    source_url=str(url or "").strip(),
                    source=self.name,
                    region=str(_pick(raw, _KEY_REGION) or "").strip(),
                    publish_date=publish_date,
                )
            )
        return items
