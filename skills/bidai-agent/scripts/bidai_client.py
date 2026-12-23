#!/usr/bin/env python3
"""BidAI headless API client for agents.

Pure standard library (no third-party dependencies). Drives the complete
bidding pipeline without opening the web UI:

    login -> project -> upload -> parse -> extract -> confirm requirements
    -> (optional materials/profile) -> self-check -> drafts -> readiness
    -> sign -> export docx + bundle zip

Environment variables:
    BIDAI_BASE_URL   default http://127.0.0.1:8001
    BIDAI_USER       default admin
    BIDAI_PASSWORD   default admin123 (local dev seed; override in production)
    BIDAI_TOKEN      optional pre-existing bearer token
"""

import argparse
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

BASE_URL = os.environ.get("BIDAI_BASE_URL", "http://127.0.0.1:8001").rstrip("/")
DEFAULT_USER = os.environ.get("BIDAI_USER", "admin")
DEFAULT_PASSWORD = os.environ.get("BIDAI_PASSWORD", "admin123")
TERMINAL_JOB_STATES = {"success", "failed", "cancelled"}


class BidAIError(Exception):
    def __init__(self, message, status=None, detail=None):
        super().__init__(message)
        self.status = status
        self.detail = detail


def _format_detail(detail):
    if detail is None:
        return "unknown error"
    if isinstance(detail, str):
        return detail
    if isinstance(detail, list):
        return "; ".join(
            d.get("msg", str(d)) if isinstance(d, dict) else str(d) for d in detail
        )
    if isinstance(detail, dict):
        if "message" in detail:
            msg = str(detail["message"])
            if "blocking" in detail:
                items = "; ".join(
                    f"{b.get('code')}: {b.get('message')}" for b in detail["blocking"]
                )
                return f"{msg} | blocking: {items}"
            return msg
        return json.dumps(detail, ensure_ascii=False)
    return str(detail)


def _normalize_path(path):
    """Windows Git Bash (MSYS2) may rewrite leading '/api/...' into a Windows path."""
    for marker in ("/api/", "/health"):
        idx = path.find(marker)
        if idx >= 0:
            return path[idx:]
    return path


def api(method, path, token=None, json_body=None, raw_body=None, content_type=None,
        timeout=180, expect="json"):
    url = BASE_URL + _normalize_path(path)
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    body = raw_body
    if json_body is not None:
        body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif content_type:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
            if expect == "bytes":
                return data, dict(resp.headers)
            if not data:
                return None, dict(resp.headers)
            parsed = json.loads(data.decode("utf-8", "ignore"))
            if isinstance(parsed, dict) and "code" in parsed and "data" in parsed:
                if parsed.get("code") not in (0, 200):
                    raise BidAIError(_format_detail(parsed.get("message")), None, parsed)
                return parsed["data"], dict(resp.headers)
            return parsed, dict(resp.headers)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "ignore")
        try:
            payload = json.loads(raw)
            detail = _format_detail(payload.get("detail", payload))
        except Exception:
            detail = raw[:500]
        raise BidAIError(f"HTTP {exc.code}: {detail}", exc.code, raw) from exc
    except urllib.error.URLError as exc:
        raise BidAIError(
            f"无法连接 BidAI ({url})，请确认服务已启动: {exc.reason}"
        ) from exc


def login(user=None, password=None):
    if os.environ.get("BIDAI_TOKEN"):
        return os.environ["BIDAI_TOKEN"]
    data, _ = api(
        "POST", "/api/auth/login",
        json_body={"username": user or DEFAULT_USER, "password": password or DEFAULT_PASSWORD},
        timeout=20,
    )
    token = data.get("access_token") if isinstance(data, dict) else None
    if not token:
        raise BidAIError("登录响应缺少 access_token")
    return token


def multipart(fields, files):
    """Build multipart/form-data body. fields: dict, files: list of (name, path)."""
    boundary = "----BidAIAgent" + uuid.uuid4().hex
    chunks = []
    for key, value in fields.items():
        chunks.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n".encode("utf-8")
        )
    for name, file_path in files:
        p = Path(file_path)
        if not p.is_file():
            raise BidAIError(f"文件不存在: {p}")
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        chunks.append(
            (
                f"--{boundary}\r\n"
                f"Content-Disposition: form-data; name=\"{name}\"; filename=\"{p.name}\"\r\n"
                f"Content-Type: {ctype}\r\n\r\n"
            ).encode("utf-8")
        )
        chunks.append(p.read_bytes())
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def wait_job(token, job, timeout=600, interval=1.0):
    if not isinstance(job, dict) or "id" not in job:
        return job
    job_id = job["id"]
    deadline = time.time() + timeout
    while time.time() < deadline:
        state, _ = api("GET", f"/api/jobs/{job_id}", token=token, timeout=20)
        status = state.get("status")
        if status in TERMINAL_JOB_STATES:
            if status == "failed":
                raise BidAIError(f"异步任务 {job_id} 失败: {state.get('error')}", detail=state)
            return state
        time.sleep(interval)
    raise BidAIError(f"异步任务 {job_id} 等待超时（{timeout}s）")


def run_pipeline(args):
    token = login(args.user, args.password)
    result = {"base_url": BASE_URL, "steps": {}}

    # 1. Project
    if args.project_id:
        pid = args.project_id
        result["steps"]["project"] = {"id": pid, "reused": True}
    else:
        project_body = {"name": args.project_name}
        for key, attr in (("tender_no", "tender_no"), ("tenderer", "tenderer"),
                          ("region", "region"), ("budget", "budget"),
                          ("submit_deadline", "deadline"), ("remark", "remark")):
            val = getattr(args, attr, None)
            if val is not None:
                project_body[key] = val
        data, _ = api("POST", "/api/projects", token=token, json_body=project_body, timeout=30)
        pid = data["id"]
        result["steps"]["project"] = {"id": pid, "reused": False}
    print(f"[1] 项目 ID = {pid}")

    # 2. Upload tender file
    if not args.tender:
        raise BidAIError("缺少招标文件：请提供 --tender <.pdf|.docx>")
    ext = Path(args.tender).suffix.lower()
    if ext not in (".pdf", ".docx"):
        raise BidAIError("招标文件仅支持 .pdf / .docx")
    body, ctype = multipart({"file_type": args.file_type}, [("file", args.tender)])
    data, _ = api("POST", f"/api/projects/{pid}/files", token=token,
                  raw_body=body, content_type=ctype, timeout=120)
    file_id = data["id"]
    result["steps"]["upload"] = data
    print(f"[2] 上传招标文件 file_id = {file_id} (v{data.get('version')})")

    # 3 & 4. Parse + Extract
    suffix = "-async" if args.use_async else ""
    if args.use_async:
        job, _ = api("POST", f"/api/files/{file_id}/parse-async", token=token, timeout=30)
        result["steps"]["parse"] = wait_job(token, job, args.job_timeout)
    else:
        result["steps"]["parse"], _ = api(
            "POST", f"/api/files/{file_id}/parse", token=token, timeout=args.job_timeout
        )
    print("[3] 解析完成")

    if args.use_async:
        job, _ = api("POST", f"/api/files/{file_id}/extract-async", token=token, timeout=30)
        result["steps"]["extract"] = wait_job(token, job, args.job_timeout)
    else:
        result["steps"]["extract"], _ = api(
            "POST", f"/api/files/{file_id}/extract", token=token, timeout=args.job_timeout
        )
    print("[4] 要求抽取完成")

    # 5. Confirm requirements (optional, default on)
    reqs, _ = api("GET", f"/api/projects/{pid}/requirements", token=token, timeout=30)
    result["steps"]["requirements"] = {"total": reqs.get("total", len(reqs.get("items", [])))}
    if args.confirm_requirements:
        confirm, _ = api("POST", f"/api/projects/{pid}/requirements/confirm",
                         token=token, json_body={"all": True}, timeout=30)
        result["steps"]["requirements"]["confirmed"] = confirm.get("updated", 0)
    print(f"[5] 要求条目 {result['steps']['requirements']['total']} 条"
          f"（已确认 {result['steps']['requirements'].get('confirmed', 0)} 条）")

    # 6a. Optional company profile
    if args.profile:
        profile_data = json.loads(Path(args.profile).read_text(encoding="utf-8"))
        data, _ = api("PUT", "/api/company/profile", token=token,
                      json_body=profile_data, timeout=30)
        result["steps"]["profile"] = data
        print("[6a] 企业资料已更新")

    # 6b. Optional materials (import -> pending; confirm only when explicitly allowed)
    if args.materials:
        bindings = []
        for mat in args.materials:
            body, ctype = multipart({"use_ai": "true" if args.use_ai else "false"},
                                    [("file", mat)])
            b, _ = api("POST", f"/api/projects/{pid}/materials/import", token=token,
                       raw_body=body, content_type=ctype, timeout=120)
            bindings.append(b)
            if args.auto_confirm_materials:
                api("POST", f"/api/projects/{pid}/material-bindings/{b['id']}/confirm",
                    token=token,
                    json_body={"status": "confirmed", "chapter_no": b.get("chapter_no"),
                               "chapter_title": b.get("chapter_title")},
                    timeout=30)
                b["status"] = "confirmed"
        result["steps"]["materials"] = bindings
        print(f"[6b] 导入材料 {len(bindings)} 份"
              f"（确认 {sum(1 for b in bindings if b.get('status') == 'confirmed')} 份）")

    # 7. Self-check (no interrupt by default for unattended agents)
    check_body = {
        "require_confirmation": bool(args.require_confirmation),
        "require_signoff": bool(args.require_signoff),
    }
    if args.use_async:
        job, _ = api("POST", f"/api/projects/{pid}/check/run-async", token=token, timeout=30)
        result["steps"]["check"] = wait_job(token, job, args.job_timeout)
    else:
        result["steps"]["check"], _ = api(
            "POST", f"/api/projects/{pid}/check/run", token=token,
            json_body=check_body, timeout=args.job_timeout
        )
    check = result["steps"]["check"]
    if isinstance(check, dict) and check.get("interrupted"):
        result["interrupted"] = check
        print(f"[7] 自查触发人工中断（stage={check.get('stage')}），需人工裁决后继续")
        return result
    print("[7] 符合性自查完成")

    # 8. Drafts
    draft_body = {"new_version": bool(args.new_version), "model": args.model}
    if args.use_async:
        job, _ = api("POST", f"/api/projects/{pid}/drafts/generate-async", token=token,
                     json_body=draft_body, timeout=30)
        result["steps"]["drafts"] = wait_job(token, job, args.job_timeout)
    else:
        result["steps"]["drafts"], _ = api(
            "POST", f"/api/projects/{pid}/drafts/generate", token=token,
            json_body=draft_body, timeout=args.job_timeout
        )
    print("[8] 标书草稿生成完成")

    # 9. Readiness gate
    readiness, _ = api("GET", f"/api/projects/{pid}/bid-doc/readiness", token=token, timeout=60)
    result["steps"]["readiness"] = readiness
    print(f"[9] 交付闸门 ready={readiness.get('ready')} "
          f"blocking={readiness.get('blocking_count')} "
          f"manual_todo={readiness.get('manual_todo_count')}")
    if not readiness.get("ready"):
        for b in readiness.get("blocking", []):
            print(f"    BLOCK {b.get('code')}: {b.get('message')}")
        raise BidAIError("标书存在阻断项，未签发；请修复后重试", detail=readiness)
    for m in readiness.get("manual_todo", []):
        print(f"    TODO  {m.get('field')}: {m.get('message')}")

    # 10. Sign
    signed, _ = api("POST", f"/api/projects/{pid}/bid-doc/sign", token=token,
                    json_body={"note": args.note or ""}, timeout=120)
    version = signed["version"]
    result["steps"]["sign"] = signed
    print(f"[10] 已签发 version=v{version}")

    # 11. Export docx + bundle zip
    out_dir = Path(args.out_dir or "bidai_out")
    out_dir.mkdir(parents=True, exist_ok=True)
    safe = "".join(c for c in (args.project_name or f"project_{pid}")
                   if c.isalnum() or c in "-_")[:40] or f"project_{pid}"
    docx_bytes, _ = api(
        "GET", f"/api/projects/{pid}/bid-doc/export?signed_version={version}",
        token=token, expect="bytes", timeout=120,
    )
    docx_path = out_dir / f"{safe}-投标文件-v{version}.docx"
    docx_path.write_bytes(docx_bytes)
    result["docx"] = str(docx_path.resolve())

    bundle_bytes, _ = api(
        "GET", f"/api/projects/{pid}/bid-doc/export-bundle?signed_version={version}",
        token=token, expect="bytes", timeout=120,
    )
    zip_path = out_dir / f"{safe}-投标文件含附件包-v{version}.zip"
    zip_path.write_bytes(bundle_bytes)
    result["bundle"] = str(zip_path.resolve())
    print(f"[11] 导出完成:\n     {docx_path}\n     {zip_path}")

    result_path = out_dir / "result.json"
    result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    result["result_json"] = str(result_path.resolve())
    return result


def main():
    parser = argparse.ArgumentParser(description="BidAI headless API client")
    parser.add_argument("command", nargs="?", default="run",
                        help="run | login | get | post")
    parser.add_argument("--base-url", default=None, help="覆盖 BIDAI_BASE_URL")
    parser.add_argument("--user", default=DEFAULT_USER)
    parser.add_argument("--password", default=DEFAULT_PASSWORD)
    # run options
    parser.add_argument("--project-id", type=int)
    parser.add_argument("--project-name", default="AI 投标项目")
    parser.add_argument("--tender-no")
    parser.add_argument("--tenderer")
    parser.add_argument("--region")
    parser.add_argument("--budget")
    parser.add_argument("--deadline")
    parser.add_argument("--remark")
    parser.add_argument("--tender", help="招标文件路径 (.pdf/.docx)")
    parser.add_argument("--file-type", default="tender_doc",
                        choices=["tender_doc", "attachment", "clarification"])
    parser.add_argument("--profile", help="企业档案 JSON 文件")
    parser.add_argument("--materials", nargs="*", default=[])
    parser.add_argument("--auto-confirm-materials", action="store_true",
                        help="自动确认材料绑定（默认仅导入为 pending，需人工确认）")
    parser.add_argument("--use-ai", dest="use_ai", action="store_true", default=True)
    parser.add_argument("--no-ai", dest="use_ai", action="store_false")
    parser.add_argument("--confirm-requirements", action="store_true", default=True)
    parser.add_argument("--no-confirm-requirements", dest="confirm_requirements",
                        action="store_false")
    parser.add_argument("--require-confirmation", action="store_true",
                        help="自查触发人工裁决中断（默认关闭，便于 agent 自动完成）")
    parser.add_argument("--require-signoff", action="store_true",
                        help="自查触发签发确认中断（默认关闭）")
    parser.add_argument("--model", default="auto",
                        choices=["auto", "api", "finetune", "template"])
    parser.add_argument("--new-version", action="store_true")
    parser.add_argument("--note", default="")
    parser.add_argument("--use-async", action="store_true", help="走异步任务队列并轮询")
    parser.add_argument("--job-timeout", type=int, default=600)
    parser.add_argument("--out-dir", default="bidai_out")
    # get/post raw commands
    parser.add_argument("--path", help="get/post 命令的目标路径")
    parser.add_argument("--body", help="post 命令的 JSON 字符串")
    args = parser.parse_args()

    global BASE_URL
    if args.base_url:
        BASE_URL = args.base_url.rstrip("/")

    try:
        if args.command == "run":
            run_pipeline(args)
        elif args.command == "login":
            print(login(args.user, args.password))
        elif args.command in ("get", "post"):
            if not args.path:
                raise BidAIError("get/post 需要 --path")
            data, _ = api(args.command.upper(), args.path, token=login(args.user, args.password),
                          json_body=json.loads(args.body) if args.body else None)
            print(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            raise BidAIError(f"未知命令: {args.command}")
    except BidAIError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
