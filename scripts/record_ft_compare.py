"""微调对比指标补录（从对比评测运行日志重建，避免重跑GPU）。"""
import httpx

EVAL = "http://127.0.0.1:8003"

BASE = ["pass", "pass", "partial", "insufficient", "pass", "pass", "insufficient", "fail",
        "insufficient", "insufficient", "insufficient", "partial", "pass", "pass",
        "insufficient", "insufficient", "insufficient", "insufficient"]
FT = ["pass", "pass", "pass", "partial", "pass", "pass", "pass", "insufficient",
      "pass", "partial", "pass", "pass", "pass", "pass", "partial", "pass", "pass", "pass"]
GOLD = ["pass", "partial", "partial", "insufficient", "pass", "pass", "pass", "insufficient",
        "insufficient", "insufficient", "insufficient", "insufficient", "pass", "pass",
        "insufficient", "insufficient", "insufficient", "insufficient"]

with httpx.Client(timeout=60) as c:
    for tag, preds in (("微调前-基座DeepSeek(判定任务)", BASE), ("微调后-本地7B(判定任务)", FT)):
        records = [{"expected_verdict": g, "actual_verdict": a} for g, a in zip(GOLD, preds)]
        m = c.post(f"{EVAL}/eval/judge/run", json={"records": records}).json()["data"]["metrics"]
        print(f"{tag}: 一致率 {m['agreement_rate']}（{m['agreed']}/{m['total']}）")
