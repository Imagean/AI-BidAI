"""E2E：custom 适配器抓取 CCGP 公开列表页 -> 入库 -> 读取验证。

bid-app 与 data-platform 的包都叫 app，同进程冲突，故爬虫步骤用子进程隔离。
"""
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DP_DIR = os.path.join(ROOT, "data-platform")
DB = os.path.join(ROOT, "bid-app", "e2e_bid.db")
if os.path.exists(DB):
    os.remove(DB)

# 1) bid-app 启动建表（含 announcement.source_url 新列）
sys.path.insert(0, os.path.join(ROOT, "bid-app"))
os.environ["DATABASE_URL"] = f"sqlite:///{DB}"
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app as bid_app  # noqa: E402

with TestClient(bid_app) as c:
    pass

# 2) 子进程执行爬虫（cwd=data-platform，指向同一 SQLite 文件）
crawl_code = f"""
from app.crawler import service
from app.crawler.generic import GenericAdapter  # noqa
result = service.run_crawl("custom", keyword="", pages=1, rate_limit_seconds=0.5,
                           list_url="http://www.ccgp.gov.cn/cggg/dfgg/gkzb/")
print("CRAWL_RESULT:", {{k: result[k] for k in ("source_name", "found", "imported", "duplicates")}})
for e in result["errors"]:
    print("ERR:", e[:150])
"""
os.environ["DATABASE_URL"] = f"sqlite:///{DB}"
proc = subprocess.run([sys.executable, "-c", crawl_code], cwd=DP_DIR, capture_output=True, text=True, encoding="utf-8", env=os.environ)
print(proc.stdout.strip()[:800])
if proc.returncode != 0:
    print("STDERR:", proc.stderr[-500:])
    sys.exit(1)

# 3) 读取验证（与 bid-app 同表）
sys.path.pop(0)
from sqlalchemy import create_engine, text  # noqa: E402

engine = create_engine(f"sqlite:///{DB}")
with engine.connect() as conn:
    rows = conn.execute(
        text("SELECT title, source_url, publish_date FROM announcement ORDER BY id DESC LIMIT 3")
    ).fetchall()
    print(f"DB rows sample: {len(rows)}")
    for r in rows:
        print("-", (r[0] or "")[:60], "|", r[2])
