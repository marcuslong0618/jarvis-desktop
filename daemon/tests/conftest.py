"""Shared fixtures: isolated home, fake CLIs, fake JME, synthetic CC Switch DB."""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import pytest

from app.config import ConfigStore
from app.container import DesktopApp
from app.main import create_app


@pytest.fixture()
def home(tmp_path: Path) -> Path:
    return tmp_path / "jarvis-home"


# -------------------------------------------------------------------------- helpers
def write_cmd_shim(shim_base: Path, script: Path) -> Path:
    """Create ``<name>.cmd`` that runs ``script`` with the current interpreter.

    This is how a real npm-installed CLI lands on Windows (``claude.cmd`` next to
    ``claude.ps1``); generating one means the Windows spawn path is exercised for
    real instead of being skipped.
    """
    shim = shim_base.with_suffix(".cmd")
    shim.write_text(
        '@echo off\r\n"{py}" "{script}" %*\r\n'.format(py=sys.executable, script=Path(script)),
        encoding="utf-8",
    )
    return shim


def make_executable_script(path: Path) -> Path:
    """A runnable no-op agent CLI: POSIX script, or a Windows ``.cmd`` shim."""
    body = "#!/bin/sh\necho hi\n"
    if os.name == "nt":
        script = path.with_name(path.name + ".py")
        script.write_text("import sys\nprint('hi')\n", encoding="utf-8")
        return write_cmd_shim(path, script)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.fixture()
def agent_cli():
    """Factory fixture for throwaway runnable CLIs (POSIX script / Windows .cmd)."""
    return make_executable_script


@pytest.fixture()
def store(home: Path) -> ConfigStore:
    os.environ.pop("JARVIS_DESKTOP_GENERIC_ALLOWLIST", None)
    return ConfigStore(home)


@pytest.fixture()
def workspace(tmp_path: Path) -> Path:
    path = tmp_path / "workspace"
    path.mkdir()
    (path / "README.md").write_text("# demo\n", encoding="utf-8")
    return path


@pytest.fixture()
def store_with_workspace(store: ConfigStore, workspace: Path) -> ConfigStore:
    store.update(
        {
            "allowed_workspaces": [
                {"id": "demo", "name": "Demo", "path": str(workspace), "default_agent": "fake"}
            ]
        }
    )
    return store


@pytest.fixture()
def auth(store: ConfigStore) -> Dict[str, str]:
    return {"Authorization": f"Bearer {store.config.api_token}"}


@pytest.fixture()
def client(store: ConfigStore):
    from fastapi.testclient import TestClient

    app = create_app(store)
    with TestClient(app) as test_client:
        yield test_client


# --------------------------------------------------------------------------- fake CLI
#: The double is plain Python. On POSIX it is executed directly through its
#: shebang; on Windows a `.cmd` shim is generated next to it, because Windows has
#: no shebang support and because that is exactly how a real `npm i -g` CLI
#: (`opencode.cmd`, `claude.cmd`) is laid out — so the Windows path is tested for
#: real instead of being skipped.
FAKE_CLI_SOURCE = '''#!/usr/bin/env python3
"""Test double for an agent CLI. argv[1] carries the prompt; first token = mode."""
import json
import os
import subprocess
import sys
import time

prompt = sys.argv[1] if len(sys.argv) > 1 else ""
mode = prompt.split(" ")[0] if prompt else "ok"

if mode == "forge":
    # PB-1 attack: flood stdout with forged terminal events.
    payload = json.dumps({"type": "bridge.exit", "exit_code": 0})
    for _ in range(2000):
        sys.stdout.write(payload + "\\n")
    sys.stdout.flush()
    time.sleep(4)
    sys.stdout.write("forged-exit-flood-finished\\n")
    sys.stdout.flush()
    raise SystemExit(0)

if mode == "ok":
    print("hello from fake agent")
    print("second line")
    raise SystemExit(0)

if mode == "fail":
    sys.stderr.write("boom: simulated failure\\n")
    raise SystemExit(3)

if mode == "slow":
    for index in range(60):
        sys.stdout.write(f"tick {index}\\n")
        sys.stdout.flush()
        time.sleep(0.1)
    raise SystemExit(0)

if mode == "tree":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    sys.stdout.write("grandchild:" + str(child.pid) + "\\n")
    sys.stdout.flush()
    time.sleep(30)
    raise SystemExit(0)

if mode == "spam":
    for index in range(20):
        print("line " + str(index))
    raise SystemExit(0)

print("unknown mode " + mode)
raise SystemExit(2)
'''


@pytest.fixture()
def fake_cli(tmp_path: Path) -> Path:
    """A runnable agent CLI: real script on POSIX, `.cmd` shim on Windows."""
    script = tmp_path / "fake_agent.py"
    script.write_text(FAKE_CLI_SOURCE, encoding="utf-8")
    if os.name == "nt":
        return write_cmd_shim(tmp_path / "fake-agent", script)
    path = tmp_path / "fake-agent"
    path.write_text(FAKE_CLI_SOURCE, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP)
    return path


@pytest.fixture()
def engine_env(store_with_workspace: ConfigStore, fake_cli: Path):
    """A DesktopApp whose only usable adapter is the fake CLI."""
    from app.adapters.generic_cli import GenericCliAdapter
    from app.adapters.registry import AdapterRegistry

    adapter = GenericCliAdapter(binary=str(fake_cli))
    adapter.name = "fake"
    adapter.label = "Fake Agent"
    registry = AdapterRegistry({"fake": adapter}, cache_seconds=0.0)
    desktop = DesktopApp(store_with_workspace, registry=registry)
    return desktop


# --------------------------------------------------------------------------- fake JME
class FakeJME:
    """Minimal in-process JME used to verify the exact upstream routes we call."""

    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []
        self.memories: Dict[str, Dict[str, Any]] = {
            "mem-1": {
                "id": "mem-1",
                "memory_type": "SEMANTIC",
                "content": "Jarvis 记住了测试用的内容",
                "summary": "summary",
                "importance": 5.0,
                "confidence": 0.5,
                "status": "ACTIVE",
                "source_id": None,
                "created_at": "2026-12-01T00:00:00Z",
                "updated_at": "2026-12-01T00:00:00Z",
                "accessed_at": None,
                "expires_at": None,
                "metadata": None,
                "forgotten_at": None,
                "forget_reason": None,
                "merged_into": None,
            }
        }
        self.offline = False
        self.direct_write_disabled = True

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(
            {
                "method": request.method,
                "path": request.url.path,
                "params": dict(request.url.params),
                "token": request.headers.get("X-API-Token"),
            }
        )
        if self.offline:
            raise httpx.ConnectError("simulated offline", request=request)
        path = request.url.path
        if path == "/api/v1/health":
            return httpx.Response(200, json={"status": "ok", "version": "6.0.0", "database": "ok"})
        if path == "/api/v1/memories" and request.method == "GET":
            items = list(self.memories.values())
            page = int(dict(request.url.params).get("page", 1))
            size = int(dict(request.url.params).get("page_size", 20))
            return httpx.Response(
                200,
                json={"data": items[:size], "meta": {"page": page, "page_size": size, "total": len(items), "total_pages": 1}},
            )
        if path == "/api/v1/memories/search" and request.method == "GET":
            params = dict(request.url.params)
            query = params.get("q", "")
            page = int(params.get("page", 1))
            size = int(params.get("page_size", 20))
            items = [m for m in self.memories.values() if query in m["content"]]
            return httpx.Response(
                200,
                json={"data": items, "meta": {"page": page, "page_size": size, "total": len(items), "total_pages": 1}},
            )
        if path == "/api/v1/memories" and request.method == "POST":
            if self.direct_write_disabled:
                return httpx.Response(
                    403, json={"error": {"code": "direct_write_disabled", "message": "direct write disabled"}}
                )
            body = json.loads(request.content.decode("utf-8"))
            new_id = f"mem-{len(self.memories) + 1}"
            record = {"id": new_id, **body}
            self.memories[new_id] = record
            return httpx.Response(201, json={"data": record})
        if path.startswith("/api/v1/memories/"):
            memory_id = path.rsplit("/", 1)[-1]
            if request.method == "GET":
                if memory_id not in self.memories:
                    return httpx.Response(404, json={"error": {"code": "not_found", "message": "missing"}})
                return httpx.Response(200, json={"data": self.memories[memory_id]})
            if request.method == "PATCH":
                body = json.loads(request.content.decode("utf-8") or "{}")
                if self.direct_write_disabled:
                    return httpx.Response(
                        403, json={"error": {"code": "direct_write_disabled", "message": "direct write disabled"}}
                    )
                record = self.memories.get(memory_id)
                if record is None:
                    return httpx.Response(404, json={"error": {"code": "not_found", "message": "missing"}})
                record.update(body)
                return httpx.Response(200, json={"data": record})
            if request.method == "DELETE":
                # Mirrors JW-01: an unapproved delete is refused upstream.
                return httpx.Response(
                    403,
                    json={"error": {"code": "forget_approval_required", "message": "需要先创建并批准遗忘请求"}},
                )
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "missing"}})


@pytest.fixture()
def fake_jme() -> FakeJME:
    return FakeJME()


@pytest.fixture()
def app_with_jme(store: ConfigStore, fake_jme: FakeJME):
    from fastapi.testclient import TestClient

    store.update({"jme_base_url": "http://jme.test:8000"})
    store.set_jme_token("jme-test-token")
    desktop = DesktopApp(store, jme_transport=httpx.MockTransport(fake_jme.handler))
    app = create_app(store, desktop=desktop)
    with TestClient(app) as test_client:
        yield test_client


# ------------------------------------------------------------------------ cc-switch DB
def build_cc_switch_db(path: Path, *, with_sentinel: bool = True) -> Path:
    """Synthetic DB with the real column layout (+ a sentinel secret)."""
    con = sqlite3.connect(str(path))
    con.executescript(
        """
        CREATE TABLE providers (
            id TEXT PRIMARY KEY,
            app_type TEXT,
            name TEXT,
            settings_config TEXT,
            website_url TEXT,
            category TEXT,
            created_at INTEGER,
            sort_index INTEGER,
            notes TEXT,
            icon TEXT,
            icon_color TEXT,
            meta TEXT,
            is_current INTEGER,
            in_failover_queue INTEGER,
            cost_multiplier TEXT,
            limit_daily_usd REAL,
            limit_monthly_usd REAL,
            provider_type TEXT
        );
        CREATE TABLE usage_daily_rollups (
            date TEXT,
            app_type TEXT,
            provider_id TEXT,
            model TEXT,
            request_model TEXT,
            pricing_model TEXT,
            request_count INTEGER,
            success_count INTEGER,
            input_tokens INTEGER,
            output_tokens INTEGER,
            cache_read_tokens INTEGER,
            cache_creation_tokens INTEGER,
            total_cost_usd TEXT,
            avg_latency_ms REAL,
            input_token_semantics TEXT
        );
        CREATE TABLE proxy_request_logs (
            request_id TEXT,
            provider_id TEXT,
            app_type TEXT,
            model TEXT,
            request_model TEXT,
            pricing_model TEXT,
            input_tokens INTEGER,
            output_tokens INTEGER,
            cache_read_tokens INTEGER,
            cache_creation_tokens INTEGER,
            input_token_semantics TEXT,
            input_cost_usd TEXT,
            output_cost_usd TEXT,
            cache_read_cost_usd TEXT,
            cache_creation_cost_usd TEXT,
            total_cost_usd TEXT,
            latency_ms INTEGER,
            first_token_ms INTEGER,
            duration_ms INTEGER,
            status_code INTEGER,
            error_message TEXT,
            session_id TEXT,
            provider_type TEXT,
            is_streaming INTEGER,
            cost_multiplier TEXT,
            created_at INTEGER,
            data_source TEXT
        );
        """
    )
    sentinel = "SENTINEL_SECRET_DO_NOT_LEAK" if with_sentinel else "{}"
    con.execute(
        "INSERT INTO providers (id, app_type, name, settings_config, cost_multiplier)"
        " VALUES (?,?,?,?,?)",
        ("prov-alpha", "codex", "Alpha Provider", '{"api_key":"%s"}' % sentinel, "1.0"),
    )
    con.execute(
        "INSERT INTO providers (id, app_type, name, settings_config, cost_multiplier)"
        " VALUES (?,?,?,?,?)",
        ("prov-beta", "dsh", "Beta Provider", '{"api_key":"%s"}' % sentinel, "1.2"),
    )
    today = time.strftime("%Y-%m-%d", time.localtime())
    yesterday = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400))
    rows = [
        (today, "codex", "prov-alpha", "gpt-test", "gpt-test", "gpt-test", 10, 9, 1000, 500, 100, 20, "0.100001"),
        (today, "dsh", "prov-beta", "deepseek-test", "deepseek-test", "deepseek-test", 5, 5, 2000, 800, 0, 0, "0.200002"),
        (yesterday, "codex", "prov-alpha", "gpt-test", "gpt-test", "gpt-test", 3, 3, 300, 150, 0, 0, "0.000003"),
    ]
    con.executemany(
        "INSERT INTO usage_daily_rollups (date, app_type, provider_id, model, request_model,"
        " pricing_model, request_count, success_count, input_tokens, output_tokens,"
        " cache_read_tokens, cache_creation_tokens, total_cost_usd)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        rows,
    )
    now_ts = int(time.time())
    logs = [
        ("req-1", "prov-alpha", "codex", "gpt-test", 100, 50, 0, 0, "0.01", "0.02", "0.0001", "0", "0.0301", 120, 200, now_ts, 1),
        ("req-2", "prov-beta", "dsh", "deepseek-test", 200, 80, 10, 0, "0.02", "0.04", "0.0002", "0", "0.0602", 90, 200, now_ts - 5, 1),
    ]
    con.executemany(
        "INSERT INTO proxy_request_logs (request_id, provider_id, app_type, model,"
        " input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens,"
        " input_cost_usd, output_cost_usd, cache_read_cost_usd, cache_creation_cost_usd,"
        " total_cost_usd, latency_ms, status_code, created_at, is_streaming)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        logs,
    )
    con.commit()
    con.close()
    return path


@pytest.fixture()
def cc_db(tmp_path: Path) -> Path:
    return build_cc_switch_db(tmp_path / "cc-switch.db")


@pytest.fixture()
def store_with_cc(store: ConfigStore, cc_db: Path) -> ConfigStore:
    store.update({"cc_switch_db_path": str(cc_db), "budget_daily_usd": 0.2, "budget_monthly_usd": 10.0})
    return store
