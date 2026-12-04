"""One-shot QR pairing: short-lived code, single redemption, local offline QR.

Security model (DESKTOP-WIN-QR-V1 §1.2)
----------------------------------------
A phone scans a QR code that a bystander can photograph, so **the QR never carries
a long-lived credential**. It carries only:

    jarvisai://pair?v=1&url=<encodeURIComponent(base_url)>&code=<32-char one-shot>

* ``code`` is 32 characters of ``secrets.token_urlsafe(24)`` entropy (192 bits),
  compared in constant time;
* it expires after ``TTL_SECONDS`` (180 s by default, hard-capped at 15 min);
* it is destroyed on the first successful claim — a replay is ``410 Gone``;
* after :data:`MAX_FAILED_ATTEMPTS` wrong codes the pairing subsystem locks for
  :data:`LOCK_SECONDS` and every outstanding session is destroyed (``429``), so a
  stolen QR cannot be brute-forced inside its 180 s window;
* the *token* is only released inside the claim response, over the caller's own
  connection, and is never written to ``audit.jsonl`` (the log records a truncated
  SHA-256 fingerprint and lengths instead).

QR generation is pure local Python (``segno``, an offline encoder), so **no
internal LAN address is ever sent to a third-party image API**.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

PAIRING_VERSION = 1
DEFAULT_TTL_SECONDS = 180
MIN_TTL_SECONDS = 30
MAX_TTL_SECONDS = 900
MAX_FAILED_ATTEMPTS = 5
LOCK_SECONDS = 300
MAX_ACTIVE_SESSIONS = 32
CODE_LENGTH = 32
PAIR_SCHEME = "jarvisai://pair"
#: Only these service keys may be handed to a phone.
SERVICE_KEYS = ("jme", "jkg", "bridge")


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def fingerprint(secret: str, keep: int = 8) -> str:
    """Truncated SHA-256 used in audit lines instead of the secret itself."""
    digest = hashlib.sha256(str(secret or "").encode("utf-8")).hexdigest()
    return f"sha256:{digest[:keep]}"


def constant_time_equals(left: str, right: str) -> bool:
    try:
        return hmac.compare_digest(str(left).encode("utf-8"), str(right).encode("utf-8"))
    except (TypeError, UnicodeError):  # pragma: no cover - defensive
        return False


def clamp_ttl(value: Any) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return DEFAULT_TTL_SECONDS
    return max(MIN_TTL_SECONDS, min(parsed, MAX_TTL_SECONDS))


def new_code() -> str:
    """Exactly :data:`CODE_LENGTH` URL-safe characters (192 bits of entropy)."""
    raw = secrets.token_urlsafe(24)
    while len(raw) < CODE_LENGTH:
        raw += secrets.token_urlsafe(24)
    return raw[:CODE_LENGTH]


def build_pair_uri(base_url: str, code: str) -> str:
    """``jarvisai://pair?v=1&url=<enc>&code=<one-shot>`` — no credential inside."""
    encoded = urllib.parse.quote(str(base_url), safe="")
    return f"{PAIR_SCHEME}?v={PAIRING_VERSION}&url={encoded}&code={code}"


# --------------------------------------------------------------------------- QR
def render_qr_svg(payload: str, scale: int = 6) -> str:
    """Encode ``payload`` as a self-contained SVG QR code using **local** code only.

    ``segno`` is a pure-Python QR encoder with no network access and no native
    dependency, so it works identically on Windows, macOS and Linux. Every emitted
    SVG is inline (no ``<image>``, no ``xlink:href``), which is what makes it safe
    to hand to the console as ``innerHTML``.
    """
    if not payload:
        raise ValueError("payload 不能为空")
    try:
        import segno  # local, offline encoder
    except Exception as exc:  # pragma: no cover - dependency guard
        raise RuntimeError("缺少 segno，无法本地生成二维码，请执行 pip install segno") from exc
    try:
        qr = segno.make(payload, error="m", boost_error=False)
    except Exception as exc:
        raise ValueError(f"二维码编码失败: {exc}") from exc
    return qr.svg_inline(scale=scale, border=4, dark="#000000", light="#ffffff")


# ----------------------------------------------------------------------- session
@dataclass
class PairingSession:
    pair_id: str
    code: str
    base_url: str
    services: Dict[str, Dict[str, Any]]
    expires_at: float
    ttl_seconds: int
    created_at: float = field(default_factory=time.time)
    claimed: bool = False
    claimed_by: Optional[str] = None
    claimed_at: Optional[float] = None

    def expired(self, now: float) -> bool:
        return now >= self.expires_at

    def preview(self) -> Dict[str, Any]:
        """What the console may display: URLs and toggles, never a token."""
        return {
            "pair_id": self.pair_id,
            "device_name": self.services.get("_device_name", ""),
            "platform": self.services.get("_platform", ""),
            "base_url": self.base_url,
            "jme_url": self.services.get("jme", {}).get("base_url"),
            "jkg_url": self.services.get("jkg", {}).get("base_url"),
            "bridge_url": self.services.get("bridge", {}).get("base_url"),
            "services": {key: bool(self.services.get(key, {}).get("enabled")) for key in SERVICE_KEYS},
        }


class PairingError(Exception):
    """Claim failure carrying the HTTP status the router must return."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = int(status)
        self.code = code
        self.message = message


class PairingService:
    """In-memory, thread-safe store of one-shot pairing sessions."""

    def __init__(self, audit: Any = None, clock: Callable[[], float] = time.time) -> None:
        self._lock = threading.Lock()
        self._sessions: Dict[str, PairingSession] = {}
        self._by_code: Dict[str, str] = {}
        #: Codes that were valid and are now spent -> replay is ``410``, not ``401``,
        #: and a replay never counts against the brute-force budget (a phone that
        #: double-taps the confirm button must not lock the desktop).
        self._consumed: Dict[str, float] = {}
        self._failures = 0
        self._locked_until: float = 0.0
        self.audit = audit
        self._clock = clock

    # ------------------------------------------------------------------ helpers
    def _prune(self, now: float) -> None:
        for pair_id in [
            pair_id
            for pair_id, session in self._sessions.items()
            if session.expired(now)
            or (session.claimed_at is not None and now - session.claimed_at > MAX_TTL_SECONDS)
        ]:
            session = self._sessions.pop(pair_id, None)
            if session is not None:
                self._by_code.pop(session.code, None)
        for code, claimed_at in list(self._consumed.items()):
            if now - claimed_at > MAX_TTL_SECONDS:
                self._consumed.pop(code, None)
        # Hard cap on concurrent sessions: oldest first.
        while len(self._sessions) > MAX_ACTIVE_SESSIONS:
            oldest = min(self._sessions.values(), key=lambda item: item.created_at)
            self._sessions.pop(oldest.pair_id, None)
            self._by_code.pop(oldest.code, None)

    def _log(self, action: str, **fields: Any) -> None:
        if self.audit is not None:
            try:
                self.audit.append(action, **fields)
            except Exception:  # pragma: no cover - audit must never break pairing
                pass

    def _locked(self, now: float) -> bool:
        return now < self._locked_until

    def _register_failure(self, now: float, client_id: str) -> None:
        """Count one unknown-code attempt; lock the subsystem after the limit.

        The counter is global, because every way to reach it requires a code that
        does not exist — so rotating the source address buys an attacker nothing.
        A *successful* claim resets it, and a replay of a spent code never touches
        it (that is a phone double-tap, not an attack).
        """
        self._failures += 1
        if self._failures >= MAX_FAILED_ATTEMPTS:
            self._locked_until = now + LOCK_SECONDS
            dropped = len(self._by_code)
            for session in self._sessions.values():
                self._by_code.pop(session.code, None)
            self._sessions.clear()
            self._failures = 0
            self._log(
                "pairing.locked",
                reason="too_many_failed_attempts",
                limit=MAX_FAILED_ATTEMPTS,
                lock_seconds=LOCK_SECONDS,
                sessions_destroyed=dropped,
                client_id=client_id or "-",
            )

    # -------------------------------------------------------------------- create
    def create(
        self,
        base_url: str,
        services: Dict[str, Dict[str, Any]],
        ttl_seconds: Any = DEFAULT_TTL_SECONDS,
        device_name: str = "",
        platform: str = "",
    ) -> Dict[str, Any]:
        ttl = clamp_ttl(ttl_seconds)
        code = new_code()
        pair_id = secrets.token_hex(8)
        claimed_services = dict(services)
        claimed_services["_device_name"] = device_name
        claimed_services["_platform"] = platform
        now = self._clock()
        session = PairingSession(
            pair_id=pair_id,
            code=code,
            base_url=base_url,
            services=claimed_services,
            expires_at=now + ttl,
            ttl_seconds=ttl,
            created_at=now,
        )
        with self._lock:
            self._prune(now)
            self._sessions[pair_id] = session
            self._by_code[code] = pair_id
            # A fresh QR means a human is at the desktop: clear the strike counter.
            self._failures = 0
        self._log(
            "pairing.create",
            pair_id=pair_id,
            code_fingerprint=fingerprint(code),
            code_length=len(code),
            ttl_seconds=ttl,
            base_url=base_url,
            services=sorted(key for key in services if key in SERVICE_KEYS),
        )
        uri = build_pair_uri(base_url, code)
        return {
            "pair_id": pair_id,
            "expires_at": _iso(session.expires_at),
            "expires_in": ttl,
            "ttl_seconds": ttl,
            "pair_uri": uri,
            "qr_uri": uri,
            "preview": session.preview(),
        }

    # --------------------------------------------------------------------- claim
    def claim(self, code: str, client_name: str = "JarvisAI Mobile", client_id: str = "") -> Dict[str, Any]:
        raw = str(code or "").strip()
        now = self._clock()
        if not raw:
            raise PairingError(401, "pairing_code_invalid", "配对码为空")
        if len(raw) > 128:
            raise PairingError(401, "pairing_code_invalid", "配对码格式非法")

        with self._lock:
            if self._locked(now):
                raise PairingError(429, "pairing_locked", "配对已锁定，请在桌面端重新生成二维码")
            if raw in self._consumed:
                raise PairingError(410, "pairing_code_used", "配对码已使用，请重新生成")
            pair_id = self._by_code.get(raw)
            session = self._sessions.get(pair_id) if pair_id else None
            if session is None:
                self._register_failure(now, client_id)
                self._log("pairing.claim_rejected", reason="unknown_code", client_id=client_id or "-")
                if self._locked(now):
                    raise PairingError(429, "pairing_locked", "错误次数过多，配对已锁定")
                raise PairingError(401, "pairing_code_invalid", "配对码无效或已使用")
            # A dictionary hit already implies equality; compare anyway so the work is
            # constant-time with respect to the code bytes.
            if not constant_time_equals(raw, session.code):
                self._register_failure(now, client_id)  # pragma: no cover - defensive
                raise PairingError(401, "pairing_code_invalid", "配对码不正确")
            if session.claimed:
                self._consumed[raw] = now
                raise PairingError(410, "pairing_code_used", "配对码已使用，请重新生成")
            if session.expired(now):
                self._sessions.pop(session.pair_id, None)
                self._by_code.pop(session.code, None)
                raise PairingError(410, "pairing_code_expired", "配对码已过期，请重新生成")

            session.claimed = True
            session.claimed_at = now
            session.claimed_by = str(client_name or "")[:80]
            # Destroy the code immediately: a second claim must not find it, and a
            # replay is recognised as "spent" (410) rather than "unknown" (401).
            self._by_code.pop(session.code, None)
            self._consumed[raw] = now
            self._failures = 0
            payload = self._bundle(session)

        self._log(
            "pairing.claim",
            pair_id=session.pair_id,
            code_fingerprint=fingerprint(raw),
            client_name=session.claimed_by,
            services=sorted(payload["services"]),
        )
        return payload

    def _bundle(self, session: PairingSession) -> Dict[str, Any]:
        """Only the services the operator ticked, and only their connection info."""
        services: Dict[str, Any] = {}
        for key in SERVICE_KEYS:
            entry = session.services.get(key) or {}
            if not entry.get("enabled"):
                continue
            item: Dict[str, Any] = {"enabled": True, "base_url": entry.get("base_url")}
            if entry.get("token"):
                item["token"] = entry["token"]
            if entry.get("node_id"):
                item["node_id"] = entry["node_id"]
            services[key] = item
        return {
            "version": PAIRING_VERSION,
            "device_name": session.services.get("_device_name", ""),
            "platform": session.services.get("_platform", ""),
            "services": services,
        }

    # -------------------------------------------------------------------- status
    def status(self, pair_id: str) -> Dict[str, Any]:
        now = self._clock()
        with self._lock:
            session = self._sessions.get(str(pair_id or ""))
            if session is None:
                if self._locked(now):
                    return {
                        "pair_id": str(pair_id or ""),
                        "status": "locked",
                        "expires_at": None,
                        "expires_in": 0,
                        "claimed_by": None,
                    }
                raise PairingError(404, "pairing_not_found", "配对会话不存在或已失效")
            return {
                "pair_id": session.pair_id,
                "status": "claimed" if session.claimed else ("expired" if session.expired(now) else "waiting"),
                "expires_at": _iso(session.expires_at),
                "expires_in": max(0, int(round(session.expires_at - now))),
                "claimed_by": session.claimed_by,
            }

    def cancel(self, pair_id: str) -> bool:
        with self._lock:
            session = self._sessions.pop(str(pair_id or ""), None)
            if session is None:
                return False
            self._by_code.pop(session.code, None)
            return True

    def active_count(self) -> int:
        with self._lock:
            return len(self._sessions)

    def locked_seconds(self) -> int:
        with self._lock:
            return max(0, int(round(self._locked_until - self._clock())))


__all__ = [
    "PairingError",
    "PairingService",
    "PairingSession",
    "DEFAULT_TTL_SECONDS",
    "MAX_FAILED_ATTEMPTS",
    "LOCK_SECONDS",
    "SERVICE_KEYS",
    "build_pair_uri",
    "render_qr_svg",
    "clamp_ttl",
    "fingerprint",
    "new_code",
]
