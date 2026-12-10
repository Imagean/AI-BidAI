"""第N轮分歧明细：python analyze_round.py <project_id>"""
import sys

import httpx

BID = "http://127.0.0.1:8001"
pid = sys.argv[1] if len(sys.argv) > 1 else "7"
c = httpx.Client(timeout=120)
tok = c.post(f"{BID}/api/auth/login", json={"username": "admin", "password": "admin123"}).json()["data"]["access_token"]
h = {"Authorization": "Bearer " + tok}
report = c.get(f"{BID}/api/projects/{pid}/check/report", headers=h).json()["data"]["items"]

sys.path.insert(0, "scripts")
from build_evalset import GOLD  # noqa: E402

for g in GOLD:
    r = next(
        (
            x
            for x in report
            if g["content"] in (x.get("tender_quote") or "") or (x.get("tender_quote") or "") in g["content"]
        ),
        None,
    )
    tag = "OK " if (r and r["verdict"] == g["expected"]) else "DIFF"
    if tag == "DIFF":
        print(f"DIFF gold={g['expected']:<12} actual={r['verdict'] if r else 'N/A':<12} {g['content'][:36]}")
        if r:
            print(f"     理由: {(r['reason'] or '')[:70]}")
