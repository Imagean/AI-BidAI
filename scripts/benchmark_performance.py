"""主链路性能基准：解析 / 抽取 / 自查 / 评分 / 草稿 / 导出。

在独立临时 SQLite + 关闭 LLM 的条件下运行，避免调用外部模型，结果可复现。
用法：
    python scripts/benchmark_performance.py [--pdf 路径] [--repeat 3] [--json 输出文件]
"""
import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bid-app"))

# 必须在导入 app 之前设置：临时库、关闭 LLM、内存 Chroma、独立存储目录
_TMP = Path(tempfile.mkdtemp(prefix="bidai_bench_"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'bench.db').as_posix()}"
os.environ["LLM_API_KEY"] = ""
os.environ["CHROMA_PATH"] = ":ephemeral:"
os.environ["EMBEDDING_MODEL"] = ""
os.environ["STORAGE_DIR"] = str(_TMP / "storage")
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


def _timed(fn):
    start = time.perf_counter()
    result = fn()
    return (time.perf_counter() - start) * 1000, result


def _default_pdf() -> Path:
    """优先使用真实招标文件 PDF；缺失时用真实招标文本（153 页）重建 PDF。"""
    candidates = sorted(
        (ROOT / "data-platform/storage/real_tender/ccgp").rglob("*招标文件*.pdf")
    )
    if candidates:
        return candidates[0]
    tender_json = ROOT / "data/real/tender_texts/105.json"
    if tender_json.exists():
        return _build_pdf_from_pages(tender_json)
    raise SystemExit("未找到基准 PDF，请用 --pdf 指定")


def _build_pdf_from_pages(source: Path) -> Path:
    """把抓取的真实招标文本按页重建成 PDF，作为解析基准输入。"""
    import pymupdf

    payload = json.loads(source.read_text(encoding="utf-8"))
    pages = [str(p or "") for p in payload.get("pages", [])]
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        if text.strip():
            page.insert_textbox(pymupdf.Rect(36, 36, 559, 806), text[:3000], fontname="china-s", fontsize=8)
    target = _TMP / "tender_105_rebuilt.pdf"
    doc.save(target)
    doc.close()
    return target



def main() -> int:
    parser = argparse.ArgumentParser(description="智标 BidAI 主链路性能基准")
    parser.add_argument("--pdf", type=Path, default=None, help="招标文件 PDF 路径")
    parser.add_argument("--repeat", type=int, default=3, help="解析重复次数")
    parser.add_argument("--json", type=Path, default=None, help="将结果写入 JSON 文件")
    args = parser.parse_args()

    pdf_path = args.pdf or _default_pdf()
    pdf_bytes = pdf_path.read_bytes()
    metrics: dict[str, float] = {}
    facts: dict[str, object] = {"pdf": pdf_path.name, "pdf_mb": round(len(pdf_bytes) / 1024 / 1024, 2)}

    with TestClient(app) as client:
        token = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).json()["data"]["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        pid = client.post("/api/projects", headers=headers, json={"name": "性能基准项目"}).json()["data"]["id"]
        upload_ms, uploaded = _timed(
            lambda: client.post(
                f"/api/projects/{pid}/files",
                headers=headers,
                files={"file": (pdf_path.name, pdf_bytes, "application/pdf")},
            )
        )
        fid = uploaded.json()["data"]["id"]
        metrics["upload"] = upload_ms

        parse_runs = []
        chunks = 0
        parse_data: dict = {}
        for _ in range(max(1, args.repeat)):
            ms, resp = _timed(lambda: client.post(f"/api/files/{fid}/parse", headers=headers))
            resp.raise_for_status()
            parse_data = resp.json()["data"]
            chunks = parse_data["chunks"]
            parse_runs.append(ms)
        metrics["parse_median"] = statistics.median(parse_runs)
        metrics["parse_min"] = min(parse_runs)
        metrics["parse_max"] = max(parse_runs)
        facts["parse_runs"] = [round(v, 1) for v in parse_runs]
        facts["chunks"] = chunks
        facts["pages"] = (parse_data.get("quality") or {}).get("pages")
        facts["chars"] = (parse_data.get("quality") or {}).get("chars")

        extract_ms, extract_resp = _timed(lambda: client.post(f"/api/files/{fid}/extract", headers=headers))
        extract_resp.raise_for_status()
        facts["requirements"] = extract_resp.json()["data"]["count"]
        metrics["extract"] = extract_ms

        check_ms, check_resp = _timed(lambda: client.post(f"/api/projects/{pid}/check/run", headers=headers))
        check_resp.raise_for_status()
        check_data = check_resp.json()["data"]
        facts["check_response"] = {
            k: check_data.get(k)
            for k in ("mode", "interrupted", "total", "pass", "partial", "fail", "insufficient")
            if k in check_data
        }
        progress = client.get(f"/api/projects/{pid}/check/progress", headers=headers).json()["data"]
        facts["check_progress"] = {
            k: progress.get(k) for k in ("status", "total", "done", "pass", "partial", "fail", "insufficient")
        }
        metrics["check"] = check_ms

        precheck_ms, precheck_resp = _timed(
            lambda: client.post(f"/api/projects/{pid}/precheck/generate", headers=headers)
        )
        precheck_resp.raise_for_status()
        facts["precheck_items"] = precheck_resp.json()["data"].get("created") or precheck_resp.json()["data"].get("count")
        metrics["precheck"] = precheck_ms

        model_ms, model_resp = _timed(
            lambda: client.post(f"/api/projects/{pid}/score-model/apply-template", headers=headers)
        )
        model_resp.raise_for_status()
        facts["score_items"] = model_resp.json()["data"]["items"]
        metrics["score_model"] = model_ms

        score_ms, score_resp = _timed(lambda: client.post(f"/api/projects/{pid}/score-calc", headers=headers))
        score_resp.raise_for_status()
        facts["score_total"] = score_resp.json()["data"].get("total")
        metrics["score_calc"] = score_ms

        # 基准造数：空企业资料下判定多为 insufficient，补一条 pass 以覆盖草稿/导出路径
        from app.db.session import SessionLocal
        from app.models.bidding import CheckResult, RequirementItem

        with SessionLocal() as db:
            req = (
                db.query(RequirementItem)
                .filter(RequirementItem.project_id == pid)
                .order_by(RequirementItem.id)
                .first()
            )
            if req is not None:
                db.add(
                    CheckResult(
                        project_id=pid,
                        requirement_id=req.id,
                        verdict="pass",
                        judge_path="calc",
                        reason="性能基准造数（仅用于覆盖草稿与导出链路）",
                        tender_quote=req.source_quote,
                        company_evidence="性能基准造数",
                    )
                )
                db.commit()

        draft_ms, draft_resp = _timed(
            lambda: client.post(f"/api/projects/{pid}/drafts/generate", headers=headers, json={"new_version": False})
        )
        draft_resp.raise_for_status()
        facts["drafts"] = draft_resp.json()["data"].get("created")
        metrics["drafts"] = draft_ms

        preview_ms, preview_resp = _timed(
            lambda: client.get(f"/api/projects/{pid}/bid-doc/preview", headers=headers, params={"draft_version": 1})
        )
        preview_resp.raise_for_status()
        facts["preview_pages"] = preview_resp.json()["data"].get("pages")
        metrics["preview"] = preview_ms

        export_ms, export_resp = _timed(
            lambda: client.get(f"/api/projects/{pid}/bid-doc/export", headers=headers, params={"draft_version": 1})
        )
        export_resp.raise_for_status()
        facts["docx_kb"] = round(len(export_resp.content) / 1024, 1)
        metrics["export_docx"] = export_ms

        # 异步队列路径：入队 → worker 执行 → 回写结果
        from app.tasks import queue
        from app.worker import process_one

        async_ms, job = _timed(lambda: queue.enqueue("file_parse", {"file_id": fid, "user_id": 1}))
        run_ms, handled = _timed(lambda: process_one("bench-worker"))
        detail = queue.get_job(job["id"])
        facts["async_job_status"] = detail["status"]
        metrics["async_enqueue"] = async_ms
        metrics["async_execute"] = run_ms

    result = {
        "environment": {
            "platform": sys.platform,
            "python": sys.version.split()[0],
            "database": "临时 SQLite",
            "llm": "关闭（规则/RAG 路径）",
            "chroma": "Ephemeral + HashEmbedding",
        },
        "facts": facts,
        "metrics_ms": {k: round(v, 1) for k, v in metrics.items()},
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.json:
        args.json.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
