"""一键启停智标 BidAI 本地服务（Windows / macOS / Linux）。

用法：
    python scripts/start_all.py              # 后台启动全部服务
    python scripts/start_all.py --no-worker  # 不启动异步 worker
    python scripts/start_all.py --with-local-llm  # 同时启动本地 v6 推理服务（8005）
    python scripts/start_all.py --stop       # 停止全部服务

服务：bid-app 8001、data-platform 8002、eval-platform 8003、model-gateway 8004、
      异步 worker、前端 Vite 5173。日志写入 logs/，进程 PID 记录在 .run/pids.json。
"""
import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG_DIR = ROOT / "logs"
RUN_DIR = ROOT / ".run"
PID_FILE = RUN_DIR / "pids.json"
IS_WIN = os.name == "nt"


def _npm_command() -> str:
    return shutil.which("npm.cmd") or shutil.which("npm") or "npm"


def services(include_local: bool = False) -> list[dict]:
    items = [
        {"name": "bid-app", "port": 8001, "cwd": "bid-app", "cmd": [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8001"]},
        {"name": "data-platform", "port": 8002, "cwd": "data-platform", "cmd": [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8002"]},
        {"name": "eval-platform", "port": 8003, "cwd": "eval-platform", "cmd": [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8003"]},
        {"name": "model-gateway", "port": 8004, "cwd": "model-gateway", "cmd": [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8004"]},
        {"name": "web", "port": 5173, "cwd": "web", "cmd": [_npm_command(), "run", "dev"]},
    ]
    merged = ROOT / "training" / "output" / "qwen25-7b-bidstyle-v6-merged"
    if include_local and merged.exists():
        items.append(
            {
                "name": "local-llm",
                "port": 8005,
                "cwd": ".",
                "cmd": [sys.executable, "scripts/local_llm_server.py"],
            }
        )
    return items


def port_in_use(port: int) -> bool:
    for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.5)
            if sock.connect_ex((host, port)) == 0:
                return True
    return False


def service_healthy(port: int) -> bool:
    """HTTP 探活（不仅是端口监听）：后端探 /health，前端探 /；5xx/连接失败视为 DOWN。"""
    base = "http://localhost" if port == 5173 else "http://127.0.0.1"
    paths = ("/",) if port == 5173 else ("/health", "/")
    for path in paths:
        try:
            with urllib.request.urlopen(f"{base}:{port}{path}", timeout=2) as resp:
                if resp.status < 500:
                    return True
        except urllib.error.HTTPError as exc:
            if exc.code < 500:
                return True
        except OSError:
            continue
    return False


def _log_tail(name: str, lines: int = 4) -> str:
    path = LOG_DIR / f"{name}.err.log"
    if not path.exists():
        return ""
    try:
        content = path.read_text(encoding="utf-8", errors="ignore").strip().splitlines()
    except OSError:
        return ""
    return "\n".join(f"    {line}" for line in content[-lines:])


def _load_pids() -> dict[str, int]:
    if PID_FILE.exists():
        try:
            return {k: int(v) for k, v in json.loads(PID_FILE.read_text("utf-8")).items()}
        except (ValueError, TypeError):
            return {}
    return {}


def _save_pids(pids: dict[str, int]) -> None:
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(json.dumps(pids, ensure_ascii=False, indent=2), encoding="utf-8")


def _spawn(name: str, cwd: Path, cmd: list[str]) -> int:
    stdout = open(LOG_DIR / f"{name}.out.log", "ab", buffering=0)
    stderr = open(LOG_DIR / f"{name}.err.log", "ab", buffering=0)
    kwargs = {}
    if IS_WIN:
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    process = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        stdin=subprocess.DEVNULL,
        stdout=stdout,
        stderr=stderr,
        **kwargs,
    )
    stdout.close()
    stderr.close()
    return process.pid


def start(no_worker: bool = False, include_local: bool = False) -> int:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    pids = _load_pids()
    svc_list = services(include_local)
    for svc in svc_list:
        if port_in_use(svc["port"]):
            print(f"[跳过] {svc['name']} 已在端口 {svc['port']} 运行")
            continue
        pid = _spawn(svc["name"], ROOT / svc["cwd"], svc["cmd"])
        pids[svc["name"]] = pid
        print(f"[启动] {svc['name']} -> 端口 {svc['port']}（pid {pid}），日志 logs/{svc['name']}.out.log")

    if not no_worker:
        old = pids.get("worker")
        if old and _pid_alive(old):
            print(f"[跳过] worker 已在运行（pid {old}）")
        else:
            pid = _spawn("worker", ROOT / "bid-app", [sys.executable, "-m", "app.worker"])
            pids["worker"] = pid
            print(f"[启动] worker（pid {pid}），日志 logs/worker.out.log")

    _save_pids(pids)
    # 等待服务 HTTP 就绪（最多 20s），避免刚打印 UP 实际尚未可用
    deadline = time.time() + 20
    status: dict[str, bool] = {}
    while time.time() < deadline:
        status = {svc["name"]: service_healthy(svc["port"]) for svc in svc_list}
        if all(status.values()):
            break
        time.sleep(1)
    print("\n服务状态（HTTP 探活）：")
    failed = []
    for svc in svc_list:
        healthy = status.get(svc["name"], False)
        print(f"  {svc['name']:<14} {svc['port']:>5}  {'UP' if healthy else 'DOWN'}")
        if not healthy:
            failed.append(svc["name"])
            tail = _log_tail(svc["name"])
            if tail:
                print(f"    最近错误日志（logs/{svc['name']}.err.log）：\n{tail}")
    print("\n前端入口：http://localhost:5173（admin / admin123）")
    print("停止服务：python scripts/start_all.py --stop")
    return 1 if failed else 0


def _pid_alive(pid: int) -> bool:
    if IS_WIN:
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
            errors="ignore",
        )
        return str(pid) in result.stdout
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _kill_tree(pid: int) -> None:
    try:
        if IS_WIN:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        else:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
    except (OSError, ProcessLookupError):
        pass


def _port_pids(port: int) -> set[int]:
    found: set[int] = set()
    if IS_WIN:
        result = subprocess.run(["netstat", "-ano"], capture_output=True, text=True, errors="ignore")
        for line in result.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 5 and parts[0].upper() == "TCP" and parts[3].upper() == "LISTENING":
                if parts[1].endswith(f":{port}"):
                    try:
                        found.add(int(parts[4]))
                    except ValueError:
                        pass
    else:
        result = subprocess.run(["lsof", "-ti", f"tcp:{port}"], capture_output=True, text=True)
        for line in result.stdout.splitlines():
            try:
                found.add(int(line.strip()))
            except ValueError:
                pass
    return found


def _worker_pids() -> set[int]:
    found: set[int] = set()
    if IS_WIN:
        script = (
            "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
            "Where-Object { $_.CommandLine -match 'app\\.worker' } | "
            "ForEach-Object { $_.ProcessId }"
        )
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            errors="ignore",
        )
        for line in result.stdout.splitlines():
            try:
                found.add(int(line.strip()))
            except ValueError:
                pass
    else:
        result = subprocess.run(["pgrep", "-f", "app.worker"], capture_output=True, text=True)
        for line in result.stdout.splitlines():
            try:
                found.add(int(line.strip()))
            except ValueError:
                pass
    return found


def stop() -> int:
    pids = _load_pids()
    killed: set[int] = set()

    for name, pid in pids.items():
        if _pid_alive(pid):
            _kill_tree(pid)
            killed.add(pid)
            print(f"[停止] {name}（pid {pid}）")

    for svc in services():
        for pid in _port_pids(svc["port"]):
            if pid in killed:
                continue
            _kill_tree(pid)
            killed.add(pid)
            print(f"[停止] 端口 {svc['port']}（pid {pid}）")

    for pid in _worker_pids():
        if pid not in killed:
            _kill_tree(pid)
            killed.add(pid)
            print(f"[停止] worker（pid {pid}）")

    if PID_FILE.exists():
        PID_FILE.unlink()
    print("完成。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="智标 BidAI 本地服务一键启停")
    parser.add_argument("--stop", action="store_true", help="停止全部服务")
    parser.add_argument("--no-worker", action="store_true", help="不启动异步 worker")
    parser.add_argument(
        "--with-local-llm", action="store_true",
        help="同时启动本地 v6 推理服务（需已合并模型，占约 3.5GB 显存）",
    )
    args = parser.parse_args()
    if args.stop:
        return stop()
    return start(no_worker=args.no_worker, include_local=args.with_local_llm)


if __name__ == "__main__":
    raise SystemExit(main())
