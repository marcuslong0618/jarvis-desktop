"""HTTP contract: /health is public, everything else needs a bearer token."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.sysinfo import platform_name


def _raw_utf8_header(value: str) -> bytes:
    """Simulate a client sending raw UTF-8 bytes in a header (server decodes latin-1)."""
    return value.encode("utf-8")


def test_health_is_public(client, store) -> None:
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    # The daemon reports the real runtime platform (win32 / darwin / linux); a
    # hardcoded value is what made a Windows run look like a Mac run to the phone.
    assert body["platform"] == platform_name()
    assert body["platform"] in ("win32", "darwin", "linux")
    assert body["node_id"] == store.config.node_id
    assert isinstance(body["detected_apps"], list)
    assert set(body) >= {"status", "version", "platform", "node_id", "jme_connected", "cc_switch_available"}


def test_protected_endpoints_require_token(client) -> None:
    for path in (
        "/api/v1/settings",
        "/api/v1/memory/status",
        "/api/v1/cost/summary",
        "/api/v1/models",
        "/api/v1/bridge/apps",
        "/api/v1/bridge/workspaces",
        "/api/v1/bridge/runs",
        "/api/v1/pairing/network-candidates",
    ):
        response = client.get(path)
        assert response.status_code == 401, path
        assert response.json()["error"]["code"] == "unauthorized"


def test_non_ascii_authorization_returns_401_not_500(client, store) -> None:
    """PA-2: a non-ASCII header must be a clean 401, never a 500 traceback."""
    header = _raw_utf8_header("Bearer 密钥🔑 неверный")
    response = client.get("/api/v1/settings", headers={"Authorization": header})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"

    # Same header shape on a POST body endpoint.
    response = client.post(
        "/api/v1/bridge/runs", headers={"Authorization": header}, json={"workspace_id": "x", "prompt": "y"}
    )
    assert response.status_code == 401


def test_wrong_token_rejected(client, store) -> None:
    response = client.get("/api/v1/settings", headers={"Authorization": "Bearer definitely-wrong"})
    assert response.status_code == 401


def test_settings_roundtrip_never_exposes_tokens(client, store, auth) -> None:
    response = client.get("/api/v1/settings", headers=auth)
    assert response.status_code == 200
    body = response.json()
    assert body["node_id"] == store.config.node_id
    assert "api_token" not in body

    updated = client.put(
        "/api/v1/settings",
        headers=auth,
        json={
            "device_name": "test-mac",
            "budget_daily_usd": 3.5,
            "jme_base_url": "http://127.0.0.1:9999",
            "jme_token": "jme-secret-token-abcd",
        },
    )
    assert updated.status_code == 200
    payload = updated.json()
    assert payload["device_name"] == "test-mac"
    assert payload["budget_daily_usd"] == 3.5
    assert payload["jme_token_masked"] == "jme...abcd"
    assert "jme-secret-token-abcd" not in json.dumps(payload)
    assert store.jme_token() == "jme-secret-token-abcd"

    config_text = (store.config_path).read_text(encoding="utf-8")
    assert "jme-secret-token-abcd" not in config_text, "JME token 必须以密文落盘"


def test_settings_rejects_bad_values(client, auth) -> None:
    assert client.put("/api/v1/settings", headers=auth, json={"listen_host": "0.0.0.0"}).status_code == 400
    assert client.put("/api/v1/settings", headers=auth, json={"listen_port": 70000}).status_code == 400
    assert client.put("/api/v1/settings", headers=auth, json={"budget_daily_usd": "abc"}).status_code == 400
    assert client.put("/api/v1/settings", headers=auth, json={"unknown_field": 1}).status_code == 400


def test_workspace_whitelist_requires_absolute_paths(client, auth) -> None:
    response = client.put("/api/v1/settings", headers=auth, json={"allowed_workspaces": [{"path": "relative/dir"}]})
    assert response.status_code == 400


def test_workspace_whitelist_accepts_each_platforms_absolute_form(client, auth) -> None:
    """A Windows drive/UNC path must be accepted, not rejected as "not absolute".

    The old check was ``path.startswith(("/", "~"))``, so ``D:\\work`` — the only
    absolute form a Windows operator can type — failed with 400 and the phone
    bridge was unusable.
    """
    from app.api.system import _looks_absolute

    for good in ("/srv/app", "~/work", "C:\\work\\app", "c:/work/app", "\\\\host\\share\\dir"):
        assert _looks_absolute(good), good
    # ``~user/x`` is fine too: ``WorkspaceEntry`` runs ``expanduser`` on it.
    for bad in ("", "relative/dir", "C:relative", "\\\\?\\C:\\work", "./x"):
        assert not _looks_absolute(bad), bad

    response = client.put(
        "/api/v1/settings",
        headers=auth,
        json={"allowed_workspaces": [{"path": "C:\\work\\app" if os.name == "nt" else "/srv/app"}]},
    )
    assert response.status_code == 200, response.text


def test_console_placeholder_or_index(client) -> None:
    response = client.get("/")
    assert response.status_code == 200
    # Before `npm run build` this is the JSON placeholder; afterwards the SPA shell.
    assert "jarvis-desktop" in response.text or "<div id=\"root\"" in response.text


def test_unbuilt_asset_path_never_returns_api_data(client, auth) -> None:
    response = client.get("/api/v1/does-not-exist", headers=auth)
    assert response.status_code == 404
    assert response.json()["error"]["code"] in ("not_found", "http_404")


def test_log_level_env_is_normalised(monkeypatch) -> None:
    """`python -m app` must not crash on JARVIS_DESKTOP_LOG_LEVEL=info (regression)."""
    import logging

    from app.main import log_level

    monkeypatch.setenv("JARVIS_DESKTOP_LOG_LEVEL", "info")
    assert log_level() == "info"
    assert getattr(logging, log_level().upper()) == logging.INFO
    monkeypatch.setenv("JARVIS_DESKTOP_LOG_LEVEL", "DEBUG")
    assert log_level() == "debug"
    monkeypatch.setenv("JARVIS_DESKTOP_LOG_LEVEL", "chatty")
    assert log_level() == "info"
    monkeypatch.delenv("JARVIS_DESKTOP_LOG_LEVEL", raising=False)
    assert log_level() == "info"


def test_unbuilt_console_hint_uses_a_valid_relative_path(client) -> None:
    """The placeholder must name a directory that exists in *this* checkout."""
    from pathlib import Path

    from app.main import build_hint, _repo_root

    hint = build_hint()
    assert "npm run build" in hint
    where = hint.split("cd ", 1)[1].split(" && ")[0]
    assert (Path(_repo_root()) / where).is_dir(), f"{where} 不是有效目录"
    assert str(Path(_repo_root())) not in hint, "提示中不得出现本机绝对路径"
