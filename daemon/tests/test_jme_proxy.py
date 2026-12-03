"""JME proxy: real route alignment, offline degradation, upstream errors, audit trail."""
from __future__ import annotations

import json
from pathlib import Path

import pytest



def test_status_reports_connected(app_with_jme, fake_jme) -> None:
    response = app_with_jme.get("/api/v1/memory/status", headers=_auth(app_with_jme))
    assert response.status_code == 200
    body = response.json()
    assert body["connected"] is True
    assert body["upstream"]["version"] == "6.0.0"
    assert fake_jme.calls[0]["path"] == "/api/v1/health"


def _auth(client) -> dict:
    return client.app.state.desktop.store.config.api_token and {
        "Authorization": "Bearer " + client.app.state.desktop.store.config.api_token
    }


def test_list_uses_real_memories_route(app_with_jme, fake_jme) -> None:
    headers = _auth(app_with_jme)
    response = app_with_jme.get("/api/v1/memory/items?limit=10&offset=0", headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body["connected"] is True
    assert body["total"] == 1
    assert body["items"][0]["id"] == "mem-1"
    call = [c for c in fake_jme.calls if c["path"] == "/api/v1/memories"][-1]
    assert call["params"]["page"] == "1"
    assert call["params"]["page_size"] == "10"
    assert call["token"] == "jme-test-token", "必须使用 X-API-Token 转发 JME 令牌"


def test_search_uses_search_route_and_offset_math(app_with_jme, fake_jme) -> None:
    headers = _auth(app_with_jme)
    response = app_with_jme.get("/api/v1/memory/items?q=测试&limit=10&offset=20", headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body["connected"] is True
    assert body["page"] == 3
    call = [c for c in fake_jme.calls if c["path"] == "/api/v1/memories/search"][-1]
    assert call["params"]["q"] == "测试"
    assert call["params"]["page"] == "3"


def test_offline_returns_200_with_reason(app_with_jme, fake_jme) -> None:
    fake_jme.offline = True
    headers = _auth(app_with_jme)

    status = app_with_jme.get("/api/v1/memory/status", headers=headers)
    assert status.status_code == 200
    assert status.json()["connected"] is False
    assert status.json()["reason"]
    assert status.json()["target_url"].startswith("http://jme.test:8000")

    listing = app_with_jme.get("/api/v1/memory/items", headers=headers)
    assert listing.status_code == 200
    assert listing.json()["connected"] is False
    assert listing.json()["items"] == []


def test_create_surfaces_direct_write_gate(app_with_jme, fake_jme) -> None:
    headers = _auth(app_with_jme)
    response = app_with_jme.post(
        "/api/v1/memory/items",
        headers=headers,
        json={"memory_type": "SEMANTIC", "content": "新记忆内容"},
    )
    assert response.status_code == 403
    body = response.json()
    assert body["error"]["code"] == "upstream_forbidden"
    assert "JME" in body["error"]["message"]

    fake_jme.direct_write_disabled = False
    ok = app_with_jme.post(
        "/api/v1/memory/items",
        headers=headers,
        json={"memory_type": "SEMANTIC", "content": "新记忆内容", "importance": 7.5},
    )
    assert ok.status_code == 200
    assert ok.json()["item"]["content"] == "新记忆内容"


def test_update_and_delete_behaviour(app_with_jme, fake_jme) -> None:
    headers = _auth(app_with_jme)
    fake_jme.direct_write_disabled = False
    patched = app_with_jme.patch("/api/v1/memory/items/mem-1", headers=headers, json={"summary": "新摘要"})
    assert patched.status_code == 200
    assert patched.json()["item"]["summary"] == "新摘要"

    deleted = app_with_jme.delete("/api/v1/memory/items/mem-1", headers=headers)
    assert deleted.status_code == 403
    assert "遗忘请求" in deleted.json()["error"]["message"]


def test_create_validation(app_with_jme) -> None:
    headers = _auth(app_with_jme)
    assert (
        app_with_jme.post("/api/v1/memory/items", headers=headers, json={"content": ""}).status_code == 400
    )
    assert (
        app_with_jme.post(
            "/api/v1/memory/items", headers=headers, json={"memory_type": "BOGUS", "content": "x"}
        ).status_code
        == 400
    )
    assert (
        app_with_jme.post(
            "/api/v1/memory/items",
            headers=headers,
            json={"memory_type": "SEMANTIC", "content": "x", "importance": 99},
        ).status_code
        == 400
    )


def test_audit_log_records_actions_without_content(app_with_jme, fake_jme) -> None:
    headers = _auth(app_with_jme)
    fake_jme.direct_write_disabled = False
    secretish = "私密内容：我的家庭住址是某个地方"
    app_with_jme.post(
        "/api/v1/memory/items", headers=headers, json={"memory_type": "SEMANTIC", "content": secretish}
    )
    app_with_jme.get("/api/v1/memory/items/mem-1", headers=headers)

    audit_path: Path = app_with_jme.app.state.desktop.store.audit_path
    assert audit_path.exists()
    text = audit_path.read_text(encoding="utf-8")
    assert "memory.create" in text
    assert "memory.read" in text
    assert secretish not in text, "审计日志不得写入记忆正文"
    first = json.loads(text.splitlines()[0])
    assert first["action"] == "memory.create"
    assert "content_fingerprint" in first


def test_invalid_jme_url_is_rejected_before_network(store) -> None:
    from app.container import DesktopApp
    from app.services.jme_proxy import JmeProxy

    store.update({"jme_base_url": "file:///etc/passwd"})
    proxy = JmeProxy(store)
    status = proxy.status()
    assert status["connected"] is False
    assert "http" in status["reason"]
    # A bad configured URL degrades like any outage: 200 + connected:false.
    listing = proxy.list_items()
    assert listing["connected"] is False
    assert listing["items"] == []
    assert "http" in listing["reason"]
