#!/usr/bin/env python3
"""Jarvis Desktop status viewer for Windows (and any other platform).

Pure standard library, so it runs under the system Python, the daemon venv, or a
bare `py -3` with no install step. It reads only local files and the loopback HTTP
endpoint, and it never prints the bearer token.

    python tray-status.py              one-shot status
    python tray-status.py --watch      refresh in place every 3 s
    python tray-status.py --json       machine-readable dump
    python tray-status.py --open       open the console in the default browser

The macOS menu-bar item lives in ``mac/tray_status.py`` next to this repo (it
needs ``rumps``); this file is deliberately tray-library-free so it works on a
stock Windows Python.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Dict, List, Optional

IS_WINDOWS = os.name == "nt"
#: Where this script lives, relative to the layout root. In the monorepo that is
#: ``desktop``; in the standalone repo it is the repo root. Used only for the hint
#: printed when the daemon is down, so the message names a path the user can type.
_SCRIPT_DIR = Path(__file__).resolve().parent
_LAYOUT_ROOT = _SCRIPT_DIR.parent
SCRIPT_LABEL = os.path.join(_LAYOUT_ROOT.name, _SCRIPT_DIR.name, "start-win.ps1") if _LAYOUT_ROOT.name else "win\\start-win.ps1"
HOME = Path(os.environ.get("JARVIS_DESKTOP_HOME", os.path.expanduser("~/.jarvis-desktop")))
PID_FILE = HOME / "daemon.pid"
TOKEN_FILE = HOME / "token"
CONFIG_FILE = HOME / "config.json"
DEFAULT_PORT = 7890


def read_config() -> Dict[str, Any]:
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def read_token() -> Optional[str]:
    try:
        value = TOKEN_FILE.read_text(encoding="utf-8").strip()
        return value or None
    except OSError:
        return None


def daemon_pid() -> Optional[int]:
    try:
        return int(PID_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def pid_alive(pid: Optional[int]) -> bool:
    """Liveness probe that works on both platforms without raising."""
    if not pid or int(pid) <= 0:
        return False
    value = int(pid)
    if IS_WINDOWS:
        try:
            completed = subprocess.run(
                ["tasklist", "/FI", f"PID eq {value}", "/NH", "/FO", "CSV"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=10.0,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError, ValueError):
            return False
        out = completed.stdout.decode("utf-8", "replace")
        for line in out.splitlines():
            fields = [part.strip().strip('"') for part in line.split('","')]
            if len(fields) >= 2 and fields[1] == str(value):
                return True
        return False
    try:
        os.kill(value, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def listen_port(config: Optional[Dict[str, Any]] = None) -> int:
    config = config if config is not None else read_config()
    try:
        return int(config.get("listen_port") or DEFAULT_PORT)
    except (TypeError, ValueError):
        return DEFAULT_PORT


def http_json(host: str, port: int, path: str, token: Optional[str], timeout: float = 1.5) -> Optional[Dict[str, Any]]:
    url = f"http://{host}:{port}{path}"
    request = urllib.request.Request(url)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read().decode("utf-8", "replace")
        parsed = json.loads(payload)
        return parsed if isinstance(parsed, dict) else None
    except (urllib.error.URLError, ValueError, OSError):
        return None


def lan_addresses() -> List[str]:
    """Non-loopback IPv4 addresses, LAN first — printed so the phone URL is obvious."""
    try:
        import socket

        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return []
    seen: List[str] = []
    for info in infos:
        addr = info[4][0]
        if addr.startswith("127.") or addr.startswith("169.254."):
            continue
        if addr not in seen:
            seen.append(addr)
    return sorted(seen, key=lambda ip: (0 if "." in ip and not ip.startswith("100.") else 1, ip))


def collect() -> Dict[str, Any]:
    config = read_config()
    port = listen_port(config)
    pid = daemon_pid()
    alive = pid_alive(pid)
    token = read_token()
    # The loopback endpoint is the authority: a stale pid file must not hide a live
    # daemon, and a live pid must not make us report a dead service as healthy.
    health = http_json("127.0.0.1", port, "/api/v1/health", None)
    if health and not alive:
        alive = True
        pid = None
    if not alive:
        health = None
    status: Dict[str, Any] = {
        "running": alive,
        "pid": pid,
        "port": port,
        "listen_host": config.get("listen_host") or "127.0.0.1",
        "device_name": config.get("device_name") or "jarvis-desktop",
        "platform": (health or {}).get("platform"),
        "health": health,
        "jme_connected": bool(health and health.get("jme_connected")),
        "cc_switch_available": bool(health and health.get("cc_switch_available")),
        "apps": [],
        "budget": None,
        "addresses": lan_addresses(),
    }
    if health and health.get("detected_apps"):
        status["apps"] = [
            app for app in health["detected_apps"] if isinstance(app, dict) and app.get("available")
        ]
    if alive and token and health:
        summary = http_json("127.0.0.1", port, "/api/v1/cost/summary?days=1", token)
        if summary and summary.get("available"):
            budget = summary.get("budget") or {}
            status["budget"] = {
                "today_usd": budget.get("today_cost_usd"),
                "limit_usd": budget.get("daily_limit_usd"),
                "alert": budget.get("alert_level"),
            }
    return status


def render(status: Dict[str, Any]) -> str:
    lines: List[str] = []
    if status["running"]:
        pid = f"  pid={status['pid']}" if status["pid"] else ""
        lines.append(f"● 守护进程运行中{pid}  port={status['port']}  host={status['listen_host']}")
    else:
        lines.append(f"○ 守护进程未运行（{SCRIPT_LABEL} 启动）")
    platform = status.get("platform")
    if platform:
        lines.append(f"  平台    {platform}")
    lines.append(f"  设备    {status['device_name']}")
    lines.append(f"  JME     {'已连接' if status['jme_connected'] else '未连接'}")
    lines.append(f"  CC Switch {'可用' if status['cc_switch_available'] else '缺失'}")
    apps = status.get("apps") or []
    lines.append("  可用 App " + (", ".join(sorted(str(app.get("name")) for app in apps)) or "无"))
    addresses = status.get("addresses") or []
    if addresses and status["running"]:
        lines.append("  手机可试地址")
        for addr in addresses:
            lines.append(f"    http://{addr}:{status['port']}")
    budget = status.get("budget")
    if budget:
        lines.append(
            f"  今日花费 ${budget.get('today_usd')} / ${budget.get('limit_usd')} ({budget.get('alert')})"
        )
    return "\n".join(lines)


def clear_screen() -> None:
    os.system("cls" if IS_WINDOWS else "clear")


def run_watch(interval: float) -> int:
    try:
        while True:
            clear_screen()
            print(render(collect()))
            print(f"\n每 {interval:g} 秒刷新，Ctrl-C 退出")
            time.sleep(interval)
    except KeyboardInterrupt:
        print("\n已退出")
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Jarvis Desktop 状态查看（Windows / 跨平台）")
    parser.add_argument("--watch", nargs="?", const=3.0, type=float, default=None, metavar="SECONDS",
                        help="持续刷新（默认 3 秒）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--open", action="store_true", help="在默认浏览器打开控制台")
    args = parser.parse_args()

    if args.open:
        url = f"http://127.0.0.1:{listen_port()}"
        webbrowser.open(url)
        print(f"已打开 {url}")
        return 0
    if args.watch is not None:
        return run_watch(max(1.0, args.watch))
    status = collect()
    print(json.dumps(status, ensure_ascii=False, indent=2) if args.json else render(status))
    return 0


if __name__ == "__main__":
    sys.exit(main())
