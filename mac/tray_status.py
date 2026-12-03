#!/usr/bin/env python3
"""Jarvis Desktop status viewer / optional macOS tray entry.

Two modes, both dependency-light:

* default           one-shot CLI status (pure stdlib, always works)
* ``--watch``       refresh every N seconds in place
* ``--tray``        use ``rumps`` for a menu-bar item when installed; otherwise
                    degrade gracefully to the CLI status output

Reads only local files and the loopback HTTP endpoint, so it never touches a
remote host and never prints the bearer token.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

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
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def http_json(path: str, token: Optional[str], timeout: float = 1.5) -> Optional[Dict[str, Any]]:
    port = int(read_config().get("listen_port") or DEFAULT_PORT)
    url = f"http://127.0.0.1:{port}{path}"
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


def collect() -> Dict[str, Any]:
    pid = daemon_pid()
    alive = pid_alive(pid)
    token = read_token()
    config = read_config()
    # A stale pid file (or one written by a wrapper) must not hide a live daemon:
    # the loopback endpoint is the authority.
    health = http_json("/api/v1/health", token)
    if health and not alive:
        alive = True
        pid = None
    if not alive:
        health = None
    status: Dict[str, Any] = {
        "running": alive,
        "pid": pid,
        "port": int(config.get("listen_port") or DEFAULT_PORT),
        "device_name": config.get("device_name") or "jarvis-mac",
        "health": health,
        "jme_connected": bool(health and health.get("jme_connected")),
        "cc_switch_available": bool(health and health.get("cc_switch_available")),
        "apps": [],
        "budget": None,
    }
    if health and health.get("detected_apps"):
        status["apps"] = [
            app for app in health["detected_apps"] if isinstance(app, dict) and app.get("available")
        ]
    if alive and token:
        summary = http_json("/api/v1/cost/summary?days=1", token)
        if summary and summary.get("available"):
            budget = summary.get("budget") or {}
            status["budget"] = {
                "today_usd": budget.get("today_cost_usd"),
                "limit_usd": budget.get("daily_limit_usd"),
                "alert": budget.get("alert_level"),
            }
    return status


def render(status: Dict[str, Any]) -> str:
    lines = []
    if status["running"]:
        lines.append(f"● 守护进程运行中  pid={status['pid']}  port={status['port']}")
    else:
        lines.append("○ 守护进程未运行（./start-mac.sh 启动）")
    lines.append(f"  设备    {status['device_name']}")
    lines.append(f"  JME     {'已连接' if status['jme_connected'] else '未连接'}")
    lines.append(f"  CC Switch {'可用' if status['cc_switch_available'] else '缺失'}")
    apps = status.get("apps") or []
    lines.append("  可用 App " + (", ".join(sorted(str(app.get("name")) for app in apps)) or "无"))
    budget = status.get("budget")
    if budget:
        lines.append(
            f"  今日花费 ${budget.get('today_usd')} / ${budget.get('limit_usd')} ({budget.get('alert')})"
        )
    return "\n".join(lines)


def run_watch(interval: float) -> int:
    try:
        while True:
            os.system("clear" if os.name != "nt" else "cls")
            print(render(collect()))
            print(f"\n每 {interval:g} 秒刷新，Ctrl-C 退出")
            time.sleep(interval)
    except KeyboardInterrupt:
        print("\n已退出")
        return 0


def run_tray() -> int:
    try:
        import rumps  # type: ignore
    except Exception:
        print("未安装 rumps，退化为命令行状态输出（pip install rumps 可启用托盘）。\n")
        print(render(collect()))
        return 0

    class JarvisApp(rumps.App):
        def __init__(self) -> None:
            super().__init__("Jarvis", title="J", quit_button="退出")
            self.menu = ["刷新状态", "打开控制台"]
            self.refresh(None)
            rumps.Timer(self.refresh, 30).start()

        def refresh(self, _sender) -> None:
            status = collect()
            self.title = "J" if status["running"] else "J·off"
            self.menu["刷新状态"].title = "刷新状态"
            self.menu.clear()
            self.menu = [
                rumps.MenuItem(render(status).replace("\n", "  ")),
                None,
                rumps.MenuItem("打开控制台", callback=self.open_console),
                rumps.MenuItem("刷新状态", callback=self.refresh),
            ]

        def open_console(self, _sender) -> None:
            port = int(read_config().get("listen_port") or DEFAULT_PORT)
            os.system(f'open "http://127.0.0.1:{port}"')

    JarvisApp().run()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Jarvis Desktop 状态查看 / 托盘入口")
    parser.add_argument("--watch", nargs="?", const=3.0, type=float, default=None, metavar="SECONDS",
                        help="持续刷新（默认 3 秒）")
    parser.add_argument("--tray", action="store_true", help="尝试启动菜单栏托盘（无 rumps 时退化）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args()

    if args.tray:
        return run_tray()
    if args.watch is not None:
        return run_watch(max(1.0, args.watch))
    status = collect()
    if args.json:
        print(json.dumps(status, ensure_ascii=False, indent=2))
    else:
        print(render(status))
    return 0


if __name__ == "__main__":
    sys.exit(main())
