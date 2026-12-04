"""QR pairing endpoints (contract 1.2).

    GET    /api/v1/pairing/network-candidates   Bearer — address picker
    POST   /api/v1/pairing/qr                   Bearer — mint a 180 s one-shot code
    GET    /api/v1/pairing/status/{pair_id}     Bearer — console polls for "claimed"
    DELETE /api/v1/pairing/session/{pair_id}    Bearer — operator cancels
    POST   /api/v1/pairing/claim                public — the phone redeems the code

``/claim`` is the only unauthenticated write in the daemon besides ``/health``.
That is deliberate and safe: the *code* is the credential, it is 192 bits of
entropy, it lives 180 s, it works once, and wrong guesses lock the subsystem. The
route never echoes the submitted code back (an error message that repeats input is
a log-injection and a token-leak vector), and it returns only the services the
operator ticked.
"""
from __future__ import annotations

import ipaddress
import urllib.parse
from typing import Any, Dict, Optional

from fastapi import APIRouter, Request

from ..container import DesktopApp
from ..errors import ApiError, BadRequest
from ..services.netinfo import network_candidates
from ..services.pairing import (
    DEFAULT_TTL_SECONDS,
    PairingError,
    PairingService,
    clamp_ttl,
    render_qr_svg,
)
from ..sysinfo import platform_name

router = APIRouter(tags=["pairing"])
public_router = APIRouter(tags=["pairing"])

#: Every field the console may send. Anything else is rejected, not ignored.
QR_FIELDS = {
    "host_ip",
    "include_jme",
    "include_jkg",
    "include_bridge",
    "jme_url",
    "jme_token",
    "jkg_url",
    "ttl_seconds",
}
MAX_URL_LEN = 400
MAX_TOKEN_LEN = 512


def _desktop(request: Request) -> DesktopApp:
    return request.app.state.desktop


def _service(request: Request) -> PairingService:
    return _desktop(request).pairing


def _client_id(request: Request) -> str:
    client = getattr(request, "client", None)
    return str(getattr(client, "host", "") or "-")


def _clean_url(value: Any, field: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) > MAX_URL_LEN:
        raise BadRequest("invalid_request", f"{field} 过长")
    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise BadRequest("invalid_request", f"{field} 必须是 http(s):// 地址")
    if parsed.username or parsed.password:
        raise BadRequest("invalid_request", f"{field} 不允许内嵌账号密码")
    return text.rstrip("/")


def _validate_host_ip(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        raise BadRequest("invalid_request", "host_ip 不能为空")
    try:
        address = ipaddress.IPv4Address(text)
    except (ipaddress.AddressValueError, ValueError):
        raise BadRequest("invalid_request", "host_ip 必须是 IPv4 地址")
    if address.is_unspecified or address.is_multicast or address.is_reserved:
        raise BadRequest("invalid_request", "host_ip 不是可用地址")
    return str(address)


#: Hostnames that always mean "this machine", on every platform.
LOOPBACK_HOSTNAMES = frozenset({"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"})


def _is_loopback_host(hostname: str) -> bool:
    text = (hostname or "").strip().lower().rstrip(".")
    if not text:
        return False
    if text in LOOPBACK_HOSTNAMES or text.endswith(".localhost"):
        return True
    try:
        host = ipaddress.ip_address(text)
    except ValueError:
        return False
    return bool(host.is_loopback or host.is_unspecified)


def _rewrite_loopback(url: str, host_ip: str) -> str:
    """Point a locally-configured JME/JKG URL at the address the phone can reach.

    ``jme_base_url`` defaults to ``http://127.0.0.1:8000``; handing that to a phone
    would pair it with *itself*. ``localhost`` and ``[::1]`` are caught as well — an
    operator who types one of those means the same thing as typing ``127.0.0.1``.
    Only the host is swapped; the port and path the operator configured survive.
    """
    if not url:
        return url
    parsed = urllib.parse.urlsplit(url)
    if not parsed.hostname:
        return url
    if not _is_loopback_host(parsed.hostname):
        return url
    netloc = host_ip if parsed.port is None else f"{host_ip}:{parsed.port}"
    return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, ""))


def _flag(body: Dict[str, Any], name: str, default: bool = True) -> bool:
    value = body.get(name, default)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


@router.get("/pairing/network-candidates")
def get_network_candidates(request: Request) -> Dict[str, Any]:
    """Every non-loopback IPv4 the phone could dial, best first."""
    app = _desktop(request)
    candidates = network_candidates()
    port = int(app.config.listen_port)
    for item in candidates:
        item["base_url"] = f"http://{item['ip']}:{port}"
    loopback_only = app.config.listen_host in ("127.0.0.1", "localhost", "::1")
    if not candidates:
        hint = (
            "未探测到手机可路由的 IPv4。若本机只有虚拟网卡（Clash/TUN、WSL、Hyper-V），"
            "请手动填写真实局域网 IP，或先用 Tailscale 组网。"
        )
    elif loopback_only:
        hint = "手机需与本机处于同一 Wi-Fi；若手机无法打开该地址，请在 Windows 防火墙放行本端口。"
    else:
        hint = "请选择手机可访问的地址（同一 Wi-Fi 用局域网地址，异地组网用 Tailscale 地址）。"
    return {
        "candidates": candidates,
        "listen": {"host": app.config.listen_host, "port": port},
        "lan_enabled": not loopback_only,
        "platform": platform_name(),
        "hint": hint,
    }


@router.post("/pairing/qr")
def create_pairing_qr(request: Request, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Mint a one-shot pairing code and its locally-rendered SVG QR code."""
    app = _desktop(request)
    body = payload or {}
    if not isinstance(body, dict):
        raise BadRequest("invalid_request", "请求体必须是 JSON 对象")
    unknown = set(body) - QR_FIELDS
    if unknown:
        raise BadRequest("invalid_request", f"不支持字段: {sorted(unknown)}")

    host_ip = _validate_host_ip(body.get("host_ip"))
    include_jme = _flag(body, "include_jme")
    include_jkg = _flag(body, "include_jkg")
    include_bridge = _flag(body, "include_bridge")
    if not any((include_jme, include_jkg, include_bridge)):
        raise BadRequest("invalid_request", "至少要勾选一项要同步的服务")

    port = int(app.config.listen_port)
    desktop_base = f"http://{host_ip}:{port}"
    config = app.config

    def reachable(url: str) -> str:
        """Rewrite a loopback URL so the phone does not dial itself."""
        return _rewrite_loopback(url, host_ip)

    services: Dict[str, Dict[str, Any]] = {}
    if include_jme:
        jme_url = reachable(_clean_url(body.get("jme_url"), "jme_url") or config.jme_base_url)
        if not jme_url:
            raise BadRequest("invalid_request", "未配置 JME 地址，请填写 jme_url")
        token = str(body.get("jme_token") or "").strip() or app.store.jme_token()
        if len(token) > MAX_TOKEN_LEN:
            raise BadRequest("invalid_request", "jme_token 过长")
        services["jme"] = {"enabled": True, "base_url": jme_url, "token": token}
    if include_jkg:
        jkg_url = reachable(_clean_url(body.get("jkg_url"), "jkg_url"))
        if not jkg_url:
            # JKG is served by the same JME process, so it inherits JME's address.
            jkg_url = services.get("jme", {}).get("base_url") or reachable(config.jme_base_url)
        services["jkg"] = {
            "enabled": True,
            "base_url": jkg_url,
            "token": services.get("jme", {}).get("token", ""),
        }
    if include_bridge:
        services["bridge"] = {
            "enabled": True,
            "base_url": desktop_base,
            "token": config.api_token,
            "node_id": config.node_id,
        }

    ttl = clamp_ttl(body.get("ttl_seconds", DEFAULT_TTL_SECONDS))
    created = _service(request).create(
        base_url=desktop_base,
        services=services,
        ttl_seconds=ttl,
        device_name=config.device_name,
        platform=platform_name(),
    )
    try:
        svg = render_qr_svg(created["qr_uri"])
    except (RuntimeError, ValueError) as exc:
        # The code is already minted and audited; tell the operator exactly what is
        # missing instead of returning a link with no QR.
        app.pairing.cancel(created["pair_id"])
        raise ApiError(500, "qr_render_failed", f"本地二维码生成失败：{exc}") from exc

    preview = dict(created["preview"])
    preview["desktop_url"] = desktop_base
    preview["listen_host"] = config.listen_host
    return {
        "pair_id": created["pair_id"],
        "expires_at": created["expires_at"],
        "expires_in": created["expires_in"],
        "ttl_seconds": created["ttl_seconds"],
        "pair_uri": created["pair_uri"],
        "qr_uri": created["qr_uri"],
        "qr_svg": svg,
        "preview": preview,
    }


@router.get("/pairing/status/{pair_id}")
def get_pairing_status(request: Request, pair_id: str) -> Dict[str, Any]:
    """What the console polls: ``waiting`` / ``claimed`` / ``expired`` / ``locked``."""
    service = _service(request)
    try:
        status = service.status(pair_id)
    except PairingError as exc:
        raise ApiError(exc.status, exc.code, exc.message) from exc
    status["locked_seconds"] = service.locked_seconds()
    return status


@router.delete("/pairing/session/{pair_id}")
def cancel_pairing_session(request: Request, pair_id: str) -> Dict[str, Any]:
    removed = _service(request).cancel(pair_id)
    if not removed:
        raise ApiError(404, "pairing_not_found", "配对会话不存在或已失效")
    return {"cancelled": True, "pair_id": pair_id}


@public_router.post("/pairing/claim")
def claim_pairing_code(request: Request, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Redeem a one-shot code. No bearer token: the code *is* the credential."""
    body = payload or {}
    if not isinstance(body, dict):
        raise BadRequest("invalid_request", "请求体必须是 JSON 对象")
    unknown = set(body) - {"code", "client_name"}
    if unknown:
        raise BadRequest("invalid_request", f"不支持字段: {sorted(unknown)}")
    code = body.get("code")
    if not isinstance(code, str) or not code.strip():
        raise BadRequest("invalid_request", "缺少一次性配对码 code")
    client_name = str(body.get("client_name") or "JarvisAI Mobile")[:80]
    service = _service(request)
    try:
        return service.claim(code, client_name=client_name, client_id=_client_id(request))
    except PairingError as exc:
        raise ApiError(exc.status, exc.code, exc.message) from exc


__all__ = ["router", "public_router", "QR_FIELDS"]
