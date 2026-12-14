import os
import tempfile

# 使用临时文件库，便于验证跨调用去重
_TMP = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_TMP.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_TMP.name}"
os.environ["APP_ENV"] = "test"

from app.crawler.base import get_adapter, list_adapters  # noqa: E402
from app.crawler.ccgp import CcgpAdapter  # noqa: E402
from app.crawler.ggzy import GgzyAdapter  # noqa: E402
from app.crawler.generic import GenericAdapter  # noqa: E402
from app.crawler import service  # noqa: E402

CCGP_HTML = """
<html><body>
<ul class="vT-srch-result-list-bid">
  <li>
    <a href="http://www.ccgp.gov.cn/cggg/dfgg/gkzb/202612/t20261201_1.htm" target="_blank">
      某市体育局办公楼装修改造项目公开招标公告
    </a>
    <p>招标公告 | 地区：江苏 | 发布时间：2026-12-01 | 采购人：某市体育局</p>
  </li>
  <li>
    <a href="http://www.ccgp.gov.cn/cggg/zygg/gkzb/202612/t20261202_2.htm" target="_blank">
      某单位服务器设备采购项目竞争性磋商公告
    </a>
    <p>磋商公告 | 地区：浙江 | 发布时间：2026-12-02</p>
  </li>
</ul>
</body></html>
"""

GGZY_JSON = {
    "data": [
        {
            "ELEMENT_TITLE": "某省道路提升改造工程招标公告",
            "ELEMENT_URL": "http://deal.ggzy.gov.cn/a/100001.html",
            "ELEMENT_DATE": "2026-12-03 09:30:00",
            "PLATFORM_NAME": "某省公共资源交易中心",
        },
        {"title": "某县医院设备采购公告", "url": "http://deal.ggzy.gov.cn/a/100002.html", "time": "2026-12-03"},
    ]
}


def test_registry_contains_sources():
    codes = {a["code"] for a in list_adapters()}
    assert {"ccgp", "ggzy", "custom"} <= codes
    assert isinstance(get_adapter("ccgp"), CcgpAdapter)
    assert isinstance(get_adapter("ggzy"), GgzyAdapter)


GENERIC_HTML = """
<html><body>
<nav><a href="/home">首页</a><a href="/list">更多</a></nav>
<div class="list">
  <li><a href="/detail/1001.html">某市体育馆改造工程施工招标公告</a> <span>2026-12-05</span></li>
  <li><a href="/detail/1002.html">某单位物业管理服务采购项目中标公告</a> <span>2026年12月6日</span></li>
  <li><a href="http://other-site.com/news/1">站外链接不应被收录的一条很长的标题文本</a></li>
  <li><a href="/detail/1003.html">物业管理食堂餐饮服务招标公告</a></li>
</div>
</body></html>
"""


def test_generic_parser():
    items = GenericAdapter().parse_html(GENERIC_HTML, base_url="http://ggzy.example.gov.cn/list", keyword="")
    # 同域3条 + 站外1条被过滤 = 3
    assert len(items) == 3
    assert items[0].title.startswith("某市体育馆")
    assert items[0].source_url.endswith("1001.html")
    assert str(items[0].publish_date) == "2026-12-05"
    assert str(items[1].publish_date) == "2026-12-06"
    # 关键词过滤
    items = GenericAdapter().parse_html(GENERIC_HTML, base_url="http://ggzy.example.gov.cn/list", keyword="物业")
    assert len(items) == 2


def test_generic_opts_validation():
    adapter = GenericAdapter()
    assert adapter.validate_opts() is not None
    assert adapter.validate_opts(list_url="ftp://x") is not None
    assert adapter.validate_opts(list_url="https://ggzy.example.gov.cn/list") is None


def test_ccgp_challenge_detection(monkeypatch):
    class FakeResp:
        text = "<html>频繁访问!中国政府采购网</html>"
        status_code = 200

        def raise_for_status(self):
            pass

    class FakeClient:
        def get(self, *a, **kw):
            return FakeResp()

    monkeypatch.setattr(CcgpAdapter, "_get_client", lambda self, timeout: FakeClient())
    try:
        CcgpAdapter().fetch("装修", 1)
        raised = False
    except RuntimeError as exc:
        raised = "反爬校验页" in str(exc)
    assert raised


def test_parse_detail_html_attachments():
    from app.crawler.base import parse_detail_html

    html = """
    <html><body>
      <script>var x = 1;</script>
      <div>某项目公开招标公告：投标人须具备电子与智能化工程二级资质。</div>
      <a href="/files/招标文件.pdf">招标文件</a>
      <a href="files/清单.xlsx">采购清单</a>
      <a href="/files/招标文件.pdf">重复链接</a>
      <a href="/notice/1.html">普通链接</a>
    </body></html>
    """
    detail = parse_detail_html(html, base_url="http://example.gov.cn/notice/1.html")
    assert "投标人须具备" in detail.text
    assert "var x" not in detail.text
    assert [n for n, _ in detail.attachments] == ["招标文件", "采购清单"]
    assert detail.attachments[0][1] == "http://example.gov.cn/files/招标文件.pdf"


def test_ccgp_parser():
    items = CcgpAdapter().parse_html(CCGP_HTML)
    assert len(items) == 2
    first = items[0]
    assert "办公楼装修" in first.title
    assert first.source_url.endswith("_1.htm")
    assert first.region == "江苏"
    assert str(first.publish_date) == "2026-12-01"


def test_ggzy_parser():
    items = GgzyAdapter().parse_json(GGZY_JSON)
    assert len(items) == 2
    assert items[0].title.startswith("某省道路")
    assert items[0].source_url.endswith("100001.html")
    assert str(items[0].publish_date) == "2026-12-03"
    assert items[1].region == ""


def test_run_crawl_import_and_dedupe(monkeypatch):
    adapter = get_adapter("ccgp")

    def fake_fetch(self, keyword, page, timeout=15.0):
        return adapter.parse_html(CCGP_HTML)

    monkeypatch.setattr(CcgpAdapter, "fetch", fake_fetch)

    result = service.run_crawl("ccgp", "测试关键词", pages=1, rate_limit_seconds=0.5)
    assert result["found"] == 2
    assert result["imported"] == 2
    assert [item["status"] for item in result["items"]] == ["imported", "imported"]
    assert all(item["id"] for item in result["items"])

    # 第二次运行：全部按标题去重，明细中标记为已存在
    result = service.run_crawl("ccgp", "测试关键词", pages=1, rate_limit_seconds=0.5)
    assert result["imported"] == 0
    assert result["duplicates"] == 2
    assert [item["status"] for item in result["items"]] == ["duplicate", "duplicate"]


def test_run_crawl_page_error_tolerant(monkeypatch):
    def bad_fetch(self, keyword, page, timeout=15.0):
        raise RuntimeError("network down")

    monkeypatch.setattr(CcgpAdapter, "fetch", bad_fetch)
    result = service.run_crawl("ccgp", "关键词", pages=1, rate_limit_seconds=0.5)
    assert result["found"] == 0
    assert result["imported"] == 0
    assert len(result["errors"]) == 1


def test_run_crawl_with_detail(monkeypatch, tmp_path):
    """with_detail：保存正文到 storage，file_path 指向 detail.txt。"""
    db = service._make_session()
    db.query(service.AnnouncementRow).delete()  # 隔离前面测试写入的公告
    db.commit()
    db.close()

    adapter = get_adapter("ccgp")
    monkeypatch.setattr(service.settings, "STORAGE_DIR", str(tmp_path))
    monkeypatch.setattr(
        CcgpAdapter, "fetch", lambda self, keyword, page, timeout=15.0, **kw: adapter.parse_html(CCGP_HTML)
    )

    from app.crawler.base import DetailPage

    monkeypatch.setattr(
        CcgpAdapter,
        "fetch_detail",
        lambda self, url, timeout=15.0: DetailPage(text="投标人须具备建筑装修装饰工程专业承包二级资质。"),
    )

    result = service.run_crawl("ccgp", "装修", pages=1, rate_limit_seconds=0, with_detail=True)
    assert result["imported"] == 2
    assert result["detail_fetched"] == 2
    assert result["files_downloaded"] == 0

    session = service._make_session()
    rows = session.query(service.AnnouncementRow).filter(
        service.AnnouncementRow.title.like("%办公楼装修%")
    ).all()
    session.close()
    assert len(rows) == 1
    saved = rows[0].file_path
    assert saved.endswith("detail.txt")
    assert "专业承包二级资质" in open(saved, encoding="utf-8").read()
