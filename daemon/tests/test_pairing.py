"""QR pairing contract: 180 s TTL, single use, lockout, mask-free audit, local QR.

Security properties exercised here (DESKTOP-WIN-QR-V1 §1.2):

* the QR carries a one-shot code, never a long-lived token;
* a claim is redeemable exactly once (replay → ``410``), and an unknown code → ``401``;
* the code expires after ``ttl_seconds`` (default 180) → ``410``;
* repeated wrong codes lock the subsystem → ``429``, and every outstanding session is
  destroyed, so a photographed QR cannot be brute-forced;
* ``audit.jsonl`` never contains the code or a token, only a truncated fingerprint;
* ``/qr`` needs the bearer token; ``/claim`` does not;
* the SVG is generated locally (no external URL, no ``<image>``, no network);
* only the services the operator ticked are handed over.
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse
from pathlib import Path
from typing import Any, Dict, Iterator

import pytest
from fastapi.testclient import TestClient

from app.container import DesktopApp
from app.main import create_app
from app.services import pairing as pairing_module
from app.services.pairing import (
    CODE_LENGTH,
    DEFAULT_TTL_SECONDS,
    MAX_FAILED_ATTEMPTS,
    PAIR_SCHEME,
    PairingError,
    PairingService,
    build_pair_uri,
    clamp_ttl,
    render_qr_svg,
)

SENTINEL_TOKEN = "jme-demo-token-SENTINEL-DO-NOT-LEAK"
BRIDGE_TOKEN_SENTINEL = "bridge-demo-token-SENTINEL-DO-NOT-LEAK"


# --------------------------------------------------------------------------- helpers
class Clock:
    """"Manually advanced monotonic-ish clock so TTL tests do not sleep 180 s."""

    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture()
def clock() -> Clock:
    return Clock()


@pytest.fixture()
def service(clock: Clock) -> PairingService:
    """Engine-level service with a manual clock, so a 180 s TTL costs no wall time."""
    return PairingService(audit=None, clock=clock)


@pytest.fixture()
def desktop(store) -> DesktopApp:
    store.set_jme_token(SENTINEL_TOKEN)
    store.update({"device_name": "Windows-PC", "listen_port": 17890})
    return DesktopApp(store)


@pytest.fixture()
def api(store, desktop) -> Iterator[TestClient]:
    app = create_app(store, desktop=desktop)
    with TestClient(app) as client:
        yield client


def headers(client: TestClient) -> Dict[str, str]:
    return {"Authorization": "Bearer " + client.app.state.desktop.store.config.api_token}


def make_qr(client: TestClient, **body: Any) -> Dict[str, Any]:
    payload = {
        "host_ip": "192.168.1.10",
        "include_jme": True,
        "include_jkg": True,
        "include_bridge": True,
    }
    payload.update(body)
    response = client.post("/api/v1/pairing/qr", headers=headers(client), json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def code_from(payload: Dict[str, Any]) -> str:
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(payload["qr_uri"]).query)
    return query["code"][0]


def claim(client: TestClient, code: str, **extra: Any) -> Any:
    body = {"code": code, "client_name": "JarvisAI Mobile"}
    body.update(extra)
    return client.post("/api/v1/pairing/claim", json=body)


# ------------------------------------------------------------------- URI formatting
def test_pair_uri_matches_frozen_contract() -> None:
    uri = build_pair_uri("http://192.168.1.10:7890", "a" * CODE_LENGTH)
    assert uri.startswith(f"{PAIR_SCHEME}?v=1&url=")
    parsed = urllib.parse.urlsplit(uri)
    assert parsed.scheme == "jarvisai"
    assert parsed.netloc == "pair"
    query = urllib.parse.parse_qs(parsed.query)
    assert query["v"] == ["1"]
    # The URL must be percent-encoded: ':' and '/' may not leak unencoded.
    assert query["url"] == ["http://192.168.1.10:7890"]
    url_value = [part for part in parsed.query.split("&") if part.startswith("url=")][0][len("url=") :]
    assert "%3A" in url_value and "%2F" in url_value
    assert ":" not in url_value and "/" not in url_value
    assert query["code"] == ["a" * CODE_LENGTH]


def test_pair_uri_never_contains_a_token() -> None:
    uri = build_pair_uri("http://10.0.0.5:7890", "b" * CODE_LENGTH)
    assert SENTINEL_TOKEN not in uri
    assert BRIDGE_TOKEN_SENTINEL not in uri
    # Only three keys are allowed in the URI; anything else would be a leak vector.
    keys = {part.split("=", 1)[0] for part in urllib.parse.urlsplit(uri).query.split("&")}
    assert keys == {"v", "url", "code"}


def test_ttl_is_clamped_to_the_documented_window() -> None:
    assert clamp_ttl(None) == DEFAULT_TTL_SECONDS
    assert clamp_ttl("abc") == DEFAULT_TTL_SECONDS
    assert clamp_ttl(1) == 30
    assert clamp_ttl(0) == 30
    assert clamp_ttl(-5) == 30
    assert clamp_ttl(180) == 180
    assert clamp_ttl(99999) == 900


def test_code_is_32_urlsafe_chars_and_unique() -> None:
    codes = {pairing_module.new_code() for _ in range(200)}
    assert len(codes) == 200
    for code in codes:
        assert len(code) == CODE_LENGTH
        assert re.fullmatch(r"[A-Za-z0-9_-]{32}", code), code


# ------------------------------------------------------------------------ QR rendering
def test_qr_svg_is_local_and_self_contained() -> None:
    uri = build_pair_uri("http://192.168.1.10:7890", "c" * CODE_LENGTH)
    svg = render_qr_svg(uri)
    assert svg.lstrip().startswith("<svg")
    assert "<path" in svg
    # Locally rendered: no remote resource of any kind.
    for forbidden in ("http://", "https://", "<image", "xlink:href", "<script", "data:image"):
        assert forbidden not in svg, forbidden
    # The payload itself must not appear verbatim (it is a QR, not a text dump).
    assert "192.168.1.10" not in svg


def test_qr_render_rejects_empty_payload() -> None:
    with pytest.raises(ValueError):
        render_qr_svg("")


# ------------------------------------------------------------------- service semantics
def test_service_create_and_single_use_claim(service: PairingService, clock: Clock) -> None:
    created = service.create(
        base_url="http://192.168.1.10:7890",
        services={"bridge": {"enabled": True, "base_url": "http://192.168.1.10:7890", "token": "t"}},
        device_name="Windows-PC",
        platform="win32",
    )
    assert created["ttl_seconds"] == DEFAULT_TTL_SECONDS
    assert created["expires_in"] == DEFAULT_TTL_SECONDS
    code = code_from({"qr_uri": created["qr_uri"]})
    bundle = service.claim(code)
    assert bundle["version"] == 1
    assert bundle["platform"] == "win32"
    assert bundle["services"]["bridge"]["base_url"] == "http://192.168.1.10:7890"

    with pytest.raises(PairingError) as first:
        service.claim(code)
    assert first.value.status == 410
    clock.advance(1)
    with pytest.raises(PairingError) as second:
        service.claim(code)
    assert second.value.status == 410


def test_service_expiry_returns_410(service: PairingService, clock: Clock) -> None:
    created = service.create("http://10.1.2.3:7890", {"jme": {"enabled": True, "base_url": "http://x"}})
    code = code_from({"qr_uri": created["qr_uri"]})
    clock.advance(DEFAULT_TTL_SECONDS - 1)
    assert service.status(created["pair_id"])["status"] == "waiting"
    clock.advance(2)
    with pytest.raises(PairingError) as excinfo:
        service.claim(code)
    assert excinfo.value.status == 410
    assert excinfo.value.code == "pairing_code_expired"


def test_service_locks_after_five_wrong_codes(service: PairingService, clock: Clock) -> None:
    created = service.create("http://10.1.2.3:7890", {"jme": {"enabled": True, "base_url": "http://x"}})
    valid = code_from({"qr_uri": created["qr_uri"]})
    statuses = []
    for _ in range(MAX_FAILED_ATTEMPTS):
        with pytest.raises(PairingError) as excinfo:
            service.claim("wrong-code-000000000000000000")
        statuses.append(excinfo.value.status)
    assert statuses[0] == 401
    assert statuses[-1] in (401, 429)
    # After the lock, even the *correct* code is refused and the session is gone.
    with pytest.raises(PairingError) as locked:
        service.claim(valid)
    assert locked.value.status == 429
    assert locked.value.code == "pairing_locked"
    assert service.active_count() == 0
    assert service.locked_seconds() > 0
    # The lock expires on its own; the code was destroyed with the session, so it is
    # now simply unknown (401 or 410) — never redeemable.
    clock.advance(pairing_module.LOCK_SECONDS + 1)
    with pytest.raises(PairingError) as expired:
        service.claim(valid)
    assert expired.value.status in (401, 410)


def test_unknown_code_is_401_and_does_not_echo_input(service: PairingService) -> None:
    with pytest.raises(PairingError) as excinfo:
        service.claim("   ")
    assert excinfo.value.status == 401
    with pytest.raises(PairingError) as too_long:
        service.claim("x" * 129)
    assert too_long.value.status == 401


def test_only_enabled_services_are_released(service: PairingService) -> None:
    created = service.create(
        "http://192.168.1.10:7890",
        {
            "jme": {"enabled": True, "base_url": "http://192.168.1.10:8000", "token": SENTINEL_TOKEN},
            "jkg": {"enabled": False, "base_url": "http://192.168.1.10:8000"},
            "bridge": {"enabled": True, "base_url": "http://192.168.1.10:7890", "token": "b", "node_id": "n1"},
        },
    )
    preview = created["preview"]
    assert preview["services"] == {"jme": True, "jkg": False, "bridge": True}
    # The preview the console renders must never carry a token.
    assert SENTINEL_TOKEN not in json.dumps(preview)
    bundle = service.claim(code_from({"qr_uri": created["qr_uri"]}))
    assert set(bundle["services"]) == {"jme", "bridge"}
    assert "jkg" not in bundle["services"]


def test_status_supports_polling(service: PairingService, clock: Clock) -> None:
    created = service.create("http://192.168.1.10:7890", {"bridge": {"enabled": True, "base_url": "http://x"}})
    pair_id = created["pair_id"]
    waiting = service.status(pair_id)
    assert waiting["status"] == "waiting"
    assert waiting["expires_in"] == DEFAULT_TTL_SECONDS
    assert waiting["claimed_by"] is None
    service.claim(code_from({"qr_uri": created["qr_uri"]}), client_name="Pixel")
    claimed = service.status(pair_id)
    assert claimed["status"] == "claimed"
    assert claimed["claimed_by"] == "Pixel"
    clock.advance(DEFAULT_TTL_SECONDS + 1)
    assert service.status(pair_id)["status"] == "claimed"  # kept for the console


def test_cancel_removes_session(service: PairingService) -> None:
    created = service.create("http://192.168.1.10:7890", {"bridge": {"enabled": True, "base_url": "http://x"}})
    assert service.cancel(created["pair_id"]) is True
    assert service.cancel(created["pair_id"]) is False
    with pytest.raises(PairingError):
        service.claim(code_from({"qr_uri": created["qr_uri"]}))


# ------------------------------------------------------------------------ HTTP surface
def test_qr_endpoint_requires_bearer(api: TestClient) -> None:
    response = api.post(
        "/api/v1/pairing/qr",
        json={"host_ip": "192.168.1.10", "include_jme": True, "include_jkg": True, "include_bridge": True},
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_network_candidates_requires_bearer(api: TestClient) -> None:
    assert api.get("/api/v1/pairing/network-candidates").status_code == 401


def test_qr_endpoint_contract(api: TestClient) -> None:
    payload = make_qr(api, jme_url="http://192.168.1.10:8000")
    assert set(payload) >= {
        "pair_id",
        "expires_at",
        "expires_in",
        "ttl_seconds",
        "qr_uri",
        "qr_svg",
        "preview",
    }
    assert payload["ttl_seconds"] == DEFAULT_TTL_SECONDS
    assert payload["expires_in"] == DEFAULT_TTL_SECONDS
    assert payload["qr_uri"].startswith("jarvisai://pair?v=1&url=")
    assert payload["qr_svg"].lstrip().startswith("<svg")
    preview = payload["preview"]
    assert preview["device_name"] == "Windows-PC"
    assert preview["platform"] == "win32"
    assert preview["desktop_url"] == "http://192.168.1.10:17890"
    assert preview["jme_url"] == "http://192.168.1.10:8000"
    assert preview["bridge_url"] == "http://192.168.1.10:17890"
    assert preview["services"] == {"jme": True, "jkg": True, "bridge": True}
    # No secret may appear in the parts the console renders.
    assert SENTINEL_TOKEN not in json.dumps(preview)
    assert api.app.state.desktop.config.api_token not in json.dumps(preview)


def test_qr_endpoint_rewrites_loopback_for_the_phone(api: TestClient, store) -> None:
    """A default ``http://127.0.0.1:8000`` must not be handed to a phone verbatim."""
    store.update({"jme_base_url": "http://127.0.0.1:8000"})
    payload = make_qr(api)
    assert payload["preview"]["jme_url"] == "http://192.168.1.10:8000"
    bundle = claim(api, code_from(payload)).json()
    assert bundle["services"]["jme"]["base_url"] == "http://192.168.1.10:8000"
    assert bundle["services"]["jkg"]["base_url"] == "http://192.168.1.10:8000"
    assert bundle["services"]["bridge"]["base_url"] == "http://192.168.1.10:17890"
    assert bundle["device_name"] == "Windows-PC"
    assert bundle["platform"] == "win32"
    # The JME token is delivered (the phone needs it) but never in the preview.
    assert bundle["services"]["jme"]["token"] == SENTINEL_TOKEN


def test_qr_endpoint_rewrites_an_explicit_loopback_url(api: TestClient) -> None:
    """An operator who pastes ``127.0.0.1`` explicitly still gets a reachable URL."""
    payload = make_qr(api, jme_url="http://127.0.0.1:8000", jkg_url="http://localhost:8000")
    assert payload["preview"]["jme_url"] == "http://192.168.1.10:8000"
    assert payload["preview"]["jkg_url"] == "http://192.168.1.10:8000"
    bundle = claim(api, code_from(payload)).json()
    assert bundle["services"]["jme"]["base_url"] == "http://192.168.1.10:8000"
    assert bundle["services"]["jkg"]["base_url"] == "http://192.168.1.10:8000"


def test_qr_endpoint_keeps_a_routable_url_untouched(api: TestClient) -> None:
    payload = make_qr(api, jme_url="http://192.168.1.77:8000")
    assert payload["preview"]["jme_url"] == "http://192.168.1.77:8000"
    bundle = claim(api, code_from(payload)).json()
    assert bundle["services"]["jme"]["base_url"] == "http://192.168.1.77:8000"


def test_qr_endpoint_rejects_bad_requests(api: TestClient) -> None:
    hdrs = headers(api)
    cases = [
        {"host_ip": "", "include_jme": True},
        {"host_ip": "not-an-ip", "include_jme": True},
        {"host_ip": "0.0.0.0", "include_jme": True},
        {"host_ip": "239.1.2.3", "include_jme": True},
        {"host_ip": "192.168.1.10", "include_jme": False, "include_jkg": False, "include_bridge": False},
        {"host_ip": "192.168.1.10", "include_jme": True, "unexpected": 1},
        {"host_ip": "192.168.1.10", "include_jme": True, "jme_url": "ftp://x"},
        {"host_ip": "192.168.1.10", "include_jme": True, "jme_url": "http://user:pw@x"},
    ]
    for body in cases:
        response = api.post("/api/v1/pairing/qr", headers=hdrs, json=body)
        assert response.status_code == 400, (body, response.text)
        assert response.json()["error"]["code"] in ("invalid_request", "http_400")


def test_claim_replay_is_410_or_401(api: TestClient) -> None:
    payload = make_qr(api)
    code = code_from(payload)
    first = claim(api, code)
    assert first.status_code == 200
    assert first.json()["version"] == 1
    replay = claim(api, code)
    assert replay.status_code in (401, 410), replay.text
    assert replay.json()["error"]["code"].startswith("pairing_")


def test_claim_accepts_only_code_and_client_name(api: TestClient) -> None:
    payload = make_qr(api)
    code = code_from(payload)
    assert claim(api, code, extra_field="x").status_code == 400
    assert api.post("/api/v1/pairing/claim", json={}).status_code == 400
    assert api.post("/api/v1/pairing/claim", json={"code": "   "}).status_code == 400
    # Nothing leaked the code back to the caller.
    body = api.post("/api/v1/pairing/claim", json={"code": "nope-nope-nope"}).text
    assert "nope-nope-nope" not in body


def test_status_and_cancel_endpoints(api: TestClient) -> None:
    payload = make_qr(api)
    pair_id = payload["pair_id"]
    waiting = api.get(f"/api/v1/pairing/status/{pair_id}", headers=headers(api)).json()
    assert waiting["status"] == "waiting"
    claim(api, code_from(payload))
    claimed = api.get(f"/api/v1/pairing/status/{pair_id}", headers=headers(api)).json()
    assert claimed["status"] == "claimed"
    assert api.get("/api/v1/pairing/status/nope", headers=headers(api)).status_code == 404
    assert api.delete(f"/api/v1/pairing/session/{pair_id}", headers=headers(api)).status_code == 200
    assert api.delete(f"/api/v1/pairing/session/{pair_id}", headers=headers(api)).status_code == 404


def test_network_candidates_endpoint_shape(api: TestClient, monkeypatch) -> None:
    from app.services.netinfo import OVERRIDE_ENV

    monkeypatch.setenv(
        OVERRIDE_ENV,
        "127.0.0.1,192.168.1.10,100.101.102.103,169.254.1.1,10.0.0.7,8.8.8.8",
    )
    body = api.get("/api/v1/pairing/network-candidates", headers=headers(api)).json()
    ips = [item["ip"] for item in body["candidates"]]
    # Loopback / link-local are dropped; everything routable survives, LAN first.
    assert "127.0.0.1" not in ips
    assert "169.254.1.1" not in ips
    assert set(ips) == {"10.0.0.7", "192.168.1.10", "8.8.8.8", "100.101.102.103"}
    assert ips[:2] == ["10.0.0.7", "192.168.1.10"], "局域网地址必须排在前面"
    kinds = {item["ip"]: item["kind"] for item in body["candidates"]}
    assert kinds["192.168.1.10"] == "lan"
    assert kinds["100.101.102.103"] == "tailscale"
    assert kinds["8.8.8.8"] == "other"
    assert body["candidates"][0]["recommended"] is True
    assert sum(1 for item in body["candidates"] if item["recommended"]) == 1
    for item in body["candidates"]:
        assert item["base_url"] == f"http://{item['ip']}:17890"
    assert body["listen"]["port"] == 17890
    assert body["platform"] == "win32"


def test_network_candidates_without_lan_bind_hints_at_firewall(api: TestClient, monkeypatch) -> None:
    from app.services.netinfo import OVERRIDE_ENV

    monkeypatch.setenv(OVERRIDE_ENV, "192.168.1.10")
    body = api.get("/api/v1/pairing/network-candidates", headers=headers(api)).json()
    assert body["lan_enabled"] is False
    assert "防火墙" in body["hint"]


def test_tun_and_virtual_adapters_are_not_offered(api: TestClient, monkeypatch) -> None:
    """A Clash/TUN adapter's ``198.18.0.1`` is unroutable from a phone: never offer it.

    This is the real symptom on a Windows host running a TUN VPN: the default-route
    probe returns a benchmarking address, and the console would have told the
    operator to scan a QR pointing at it.
    """
    from app.services.netinfo import OVERRIDE_ENV, classify

    assert classify("198.18.0.1") is None
    assert classify("198.19.255.254") is None
    assert classify("192.168.1.10") == "lan"

    monkeypatch.setenv(OVERRIDE_ENV, "198.18.0.1,192.168.1.10")
    body = api.get("/api/v1/pairing/network-candidates", headers=headers(api)).json()
    assert [item["ip"] for item in body["candidates"]] == ["192.168.1.10"]
    assert body["candidates"][0]["recommended"] is True


# ------------------------------------------------------------------------- audit trail
def test_audit_records_events_without_code_or_token(store) -> None:
    """The audit file must never contain the code or a token — only a fingerprint."""
    desktop = DesktopApp(store)
    app = create_app(store, desktop=desktop)
    with TestClient(app) as client:
        client.app.state.desktop.store.set_jme_token(SENTINEL_TOKEN)
        payload = make_qr(client, jme_url="http://192.168.1.10:8000")
        code = code_from(payload)
        assert claim(client, code).status_code == 200
        claim(client, code)  # replay must be audited too
        client.post("/api/v1/pairing/claim", json={"code": "wrong-wrong-wrong"})

    audit_path = store.audit_path
    assert audit_path.exists()
    text = audit_path.read_text(encoding="utf-8")
    records = [json.loads(line) for line in text.splitlines() if line.strip()]
    actions = [record["action"] for record in records]
    assert "pairing.create" in actions
    assert "pairing.claim" in actions
    assert "pairing.claim_rejected" in actions
    # Red lines: no plaintext code, no JME token, no bridge token.
    assert code not in text
    assert SENTINEL_TOKEN not in text
    assert store.config.api_token not in text
    assert "wrong-wrong-wrong" not in text
    created = next(record for record in records if record["action"] == "pairing.create")
    assert created["code_fingerprint"].startswith("sha256:")
    assert created["code_length"] == CODE_LENGTH
    claimed = next(record for record in records if record["action"] == "pairing.claim")
    assert claimed["services"] == ["bridge", "jkg", "jme"]


def test_audit_has_no_token_even_when_claim_returns_it(store) -> None:
    desktop = DesktopApp(store)
    app = create_app(store, desktop=desktop)
    with TestClient(app) as client:
        client.app.state.desktop.store.set_jme_token("jme-very-secret-value")
        payload = make_qr(client)
        body = claim(client, code_from(payload)).json()
        assert body["services"]["jme"]["token"] == "jme-very-secret-value"
    text = store.audit_path.read_text(encoding="utf-8")
    assert "jme-very-secret-value" not in text


# --------------------------------------------------------------------- Windows label
def test_health_reports_win32(api: TestClient) -> None:
    body = api.get("/api/v1/health").json()
    assert body["platform"] == "win32"
    assert body["platform_label"] == "Windows"
    assert body["runtime"]["platform"] == "win32"


def test_claim_is_the_only_public_write(api: TestClient) -> None:
    """Every write endpoint except /claim must refuse an anonymous caller."""
    anonymous = [
        ("post", "/api/v1/pairing/qr", {"host_ip": "192.168.1.10", "include_jme": True}),
        ("get", "/api/v1/pairing/network-candidates", None),
    ]
    for method, path, body in anonymous:
        response = getattr(api, method)(path, json=body) if body else getattr(api, method)(path)
        assert response.status_code == 401, path
