"""探测CCGP真实公告可达性（扩容评测集的可行性验证）。"""
import re
import time

import requests

h = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
s = requests.Session()
s.headers.update(h)
r = s.get("http://www.ccgp.gov.cn/zcfg/mof/idx.htm", timeout=15)
ok = "频繁访问" not in r.text and r.status_code == 200
print("列表页可达:", ok, r.status_code, len(r.text))
if ok:
    links = re.findall(r'href="(/zcfg/[^"]+htm)"', r.text)[:2]
    for u in links:
        time.sleep(2)
        try:
            r2 = s.get("http://www.ccgp.gov.cn" + u, timeout=15)
            print("详情页", u, r2.status_code, "反爬" if "频繁访问" in r2.text else "OK")
        except Exception as e:
            print("详情页", u, "ERR", str(e)[:50])
