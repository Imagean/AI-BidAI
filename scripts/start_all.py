"""智标 BidAI 一键启动 / 停止 / 状态查看。

用法（Windows，推荐使用 Anaconda Python 3.12）：
    python scripts/start_all.py                # 后台启动全部服务（local-llm 可选，默认不开）
    python scripts/start_all.py --no-worker    # 不启动异步 worker
    python scripts/start_all.py --with-llm     # 连本地微调模型一起起（吃约 5GB 显存）
    python scripts/start_all.py --status       # 查看各服务运行状态
    python scripts/start_all.py --stop         # 停止全部由本脚本启动的服务
    python scripts/start_all.py --restart      # 先停后起

设计：
- 幂等：端口已被占用则跳过，不重复起；PID 记录 .run/pids.json，日志 logs/。
- 服务：bid-app(8001)、data-platform(8002)、eval-platform(8003)、model-gateway(8004)、
        worker（bid-app 内异步队列）、web(Vite 5173)、local-llm(8005, 可选)。
- 后端进程用 DETACHED_PROCESS 脱离终端，关掉窗口也不死。
- Python 解释器优先用 Anaconda 3.12（项目依赖装在那），可通过 PYTHON 环境变量覆盖。
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUN_DIR = ROOT / ".run"
LOG_DIR = ROOT / "logs"
PIDS_FILE = RUN_DIR / "pids.json"

# Windows 后台启动标志：新建进程组 + 脱离控制台
DETACHED = 0
if os.name == "nt":
    DETACHED = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    DETACHED |= CREATE_NO_WINDOW

# 服务定义：name -> (端口, 启动命令, cwd)
# 命令里的 {python} 会被解析到的 Python 解释器替换。
SERVICES: dict[str, dict] = {
    "bid-app": {
        "port": 8001,
        "cmd": ["{python}", "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8001"],
        "cwd": ROOT / "bid-app",
        "health": "http://127.0.0.1:8001/health",
        "core": True,
    },
    "data-platform": {
        "port": 8002,
        "cmd": ["{python}", "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8002"],
        "cwd": ROOT / "data-platform",
        "health": "http://127.0.0.1:8002/health",
        "core": True,
    },
    "eval-platform": {
        "port": 8003,
        "cmd": ["{python}", "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8003"],
        "cwd": ROOT / "eval-platform",
        "health": "http://127.0.0.1:8003/health",
        "core": True,
    },
    "model-gateway": {
        "port": 8004,
        "cmd": ["{python}", "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8004"],
        "cwd": ROOT / "model-gateway",
        "health": "http://127.0.0.1:8004/health",
        "core": True,
    },
    "web": {
        "port": 5173,
        "cmd": ["{npm}", "run", "dev", "--", "--host", "127.0.0.1", "--port", "5173"],
        "cwd": ROOT / "web",
        "health": "http://127.0.0.1:5173",
        "core": True,
    },
    "worker": {
        "port": None,
        "cmd": ["{python}", "-m", "app.worker"],
        "cwd": ROOT / "bid-app",
        "health": None,
        "core": False,
    },
    "local-llm": {
        "port": 8005,
        "cmd": ["{python}", "scripts/local_llm_server.py", "--port", "8005"],
        "cwd": ROOT,
        "health": "http://127.0.0.1:8005/health",
        "core": False,
        "optional": True,
    },
}


def resolve_npm() -> str:
    """解析 npm 可执行文件（Windows 上是 npm.cmd，且在 shell 外需用全路径）。"""
    override = os.environ.get("NPM")
    if override:
        return override
    if os.name == "nt":
        # shutil.which 在 Windows 会返回 npm.cmd
        import shutil

        found = shutil.which("npm.cmd") or shutil.which("npm")
        if found:
            return found
    return "npm"


def resolve_python() -> str:
    """优先 Anaconda 3.12（项目依赖装在那），再退回当前解释器。"""
    override = os.environ.get("PYTHON")
    if override:
        return override
    candidates = [
        Path(r"C:\ProgramData\anaconda3\python.exe"),
        Path(r"C:\ProgramData\anaconda3\python"),
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    return sys.executable


def port_in_use(port: int | None) -> bool:
    if not port:
        return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def pid_alive(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    out = subprocess.run(
        ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
        capture_output=True, text=True, encoding="utf-8", errors="ignore",
    ).stdout
    return str(pid) in out and "No tasks" not in out


def load_pids() -> dict[str, int]:
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    if not PIDS_FILE.exists():
        return {}
    try:
        return json.loads(PIDS_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def save_pids(pids: dict[str, int]) -> None:
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    PIDS_FILE.write_text(json.dumps(pids, indent=2, ensure_ascii=False), encoding="utf-8")


def log_path(name: str, kind: str) -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    return LOG_DIR / f"{name}.{kind}.log"


def health_check(url: str | None, timeout: float = 2.0) -> bool:
    if not url:
        return False
    import urllib.request

    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return 200 <= resp.status < 400
    except Exception:
        return False


def start_service(name: str, spec: dict, python: str, npm: str) -> str:
    port = spec["port"]
    if port_in_use(port):
        return f"skip  {name:<15} 端口 {port} 已被占用（视为已在运行）"

    # 无端口服务（worker）：用 pids.json 记录判重，避免重复起多个 worker
    if not port:
        old_pid = load_pids().get(name)
        if old_pid and pid_alive(old_pid):
            return f"skip  {name:<15} PID {old_pid} 已在运行（无端口服务按 PID 判重）"

    repl = {"{python}": python, "{npm}": npm}
    cmd = [repl.get(part, part) for part in spec["cmd"]]
    cwd = spec["cwd"]
    if not cwd.exists():
        return f"FAIL  {name:<15} 目录不存在: {cwd}"

    out_f = log_path(name, "out").open("w", encoding="utf-8")
    err_f = log_path(name, "err").open("w", encoding="utf-8")
    kwargs = dict(cwd=str(cwd), stdout=out_f, stderr=err_f, stdin=subprocess.DEVNULL)
    if DETACHED:
        kwargs["creationflags"] = DETACHED
    proc = subprocess.Popen(cmd, **kwargs)
    out_f.close()
    err_f.close()

    pids = load_pids()
    pids[name] = proc.pid
    save_pids(pids)

    time.sleep(0.4)
    state = "started" if proc.poll() is None else "exited"
    return f"{state:<5} {name:<15} PID {proc.pid:<7} port {port or '-':<5} -> logs/{name}.out.log"


def kill_pid(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            pass


def listening_pids(port: int) -> set[int]:
    """找出端口上真实监听、且确认属于本项目的 PID（防止误杀其他程序）。"""
    found: set[int] = set()
    if os.name != "nt":
        return found
    try:
        out = subprocess.run(
            ["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True,
            encoding="utf-8", errors="ignore",
        ).stdout
        needle = f":{port} "
        pids_on_port: list[int] = []
        for line in out.splitlines():
            if "LISTENING" in line and needle in line:
                parts = line.split()
                if parts and parts[-1].isdigit():
                    pids_on_port.append(int(parts[-1]))
        # 核对进程名：项目服务端口上只可能是 python.exe / node.exe，
        # 据此排除 system/其他程序，避免误杀（tasklist 拿进程名，不依赖被禁用的 wmic/PowerShell）
        for pid in pids_on_port:
            info = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, encoding="utf-8", errors="ignore",
            ).stdout.lower()
            if "python.exe" in info or "node.exe" in info:
                found.add(pid)
    except Exception:
        pass
    return found


def stop_all() -> None:
    pids = load_pids()
    # 双保险：记录中的 PID + 端口上真实监听的 PID（后者防记录失配）
    to_kill: dict[str, set[int]] = {}
    for name, pid in pids.items():
        if pid_alive(pid):
            to_kill.setdefault(name, set()).add(pid)
    for name, spec in SERVICES.items():
        port = spec.get("port")
        if port:
            for real_pid in listening_pids(port):
                # 别误杀系统关键进程：只处理 python/node 类（通过存在性判断）
                if real_pid and pid_alive(real_pid):
                    to_kill.setdefault(name, set()).add(real_pid)

    if not to_kill:
        print("没有需要停止的服务进程。")
        save_pids({})
        return

    for name, pid_set in to_kill.items():
        for pid in pid_set:
            kill_pid(pid)
            print(f"stop  {name:<15} PID {pid}")
    save_pids({})
    print("已清空 .run/pids.json")


def show_status() -> None:
    print(f"{'服务':<16}{'端口':<8}{'PID':<9}{'进程':<8}{'健康'}")
    print("-" * 52)
    pids = load_pids()
    for name, spec in SERVICES.items():
        port = spec["port"]
        pid = pids.get(name)
        alive = bool(pid and pid_alive(pid))
        listening = port_in_use(port)
        health = "OK" if spec.get("health") and health_check(spec["health"]) else ("-" if not spec.get("health") else "—")
        state = "运行中" if alive or listening else "未启动"
        print(f"{name:<16}{str(port or '-'):<8}{str(pid or '-'):<9}{state:<8}{health}")


def main() -> int:
    ap = argparse.ArgumentParser(description="智标 BidAI 一键启动器")
    ap.add_argument("--stop", action="store_true", help="停止全部服务")
    ap.add_argument("--status", action="store_true", help="查看服务状态")
    ap.add_argument("--restart", action="store_true", help="先停后起")
    ap.add_argument("--no-worker", action="store_true", help="不启动异步 worker")
    ap.add_argument("--with-llm", action="store_true", help="连本地微调模型一起启动（吃约 5GB 显存）")
    args = ap.parse_args()

    if args.stop:
        stop_all()
        return 0
    if args.status:
        show_status()
        return 0
    if args.restart:
        stop_all()
        time.sleep(1)

    python = resolve_python()
    npm = resolve_npm()
    print(f"Python: {python}")
    print(f"npm:    {npm}")
    print(f"项目根: {ROOT}")
    print("-" * 60)

    targets = dict(SERVICES)
    if args.no_worker:
        targets.pop("worker", None)
    if not args.with_llm:
        targets.pop("local-llm", None)

    # 先起后端基础设施，再起 worker 和前端，避免前端先起来连不上后端
    order = ["bid-app", "data-platform", "eval-platform", "model-gateway", "worker", "web", "local-llm"]
    for name in order:
        if name in targets:
            print(start_service(name, targets[name], python, npm))

    print("-" * 60)
    print("等待服务就绪（最多 30 秒）...")
    for _ in range(30):
        if health_check("http://127.0.0.1:8001/health") and health_check("http://127.0.0.1:5173", timeout=1):
            break
        time.sleep(1)

    print()
    show_status()
    print()
    print("启动完成。访问地址：")
    print("  前端界面   http://localhost:5173")
    print("  主 API     http://127.0.0.1:8001/docs")
    print("  数据平台   http://127.0.0.1:8002/docs")
    print("  评测平台   http://127.0.0.1:8003/docs")
    print("  模型网关   http://127.0.0.1:8004/docs")
    print("停止全部： python scripts/start_all.py --stop")
    return 0


if __name__ == "__main__":
    sys.exit(main())
