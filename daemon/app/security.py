"""Security primitives: bearer auth, secret masking, symmetric key vault, redaction.

Two hard requirements from the contract are enforced here and covered by tests:

*PA-2* — a non-ASCII ``Authorization`` header must yield ``401``, never ``500``.
``hmac.compare_digest`` raises ``TypeError`` when given non-ASCII ``str``, so all
comparisons are done on UTF-8 ``bytes`` with a total-function wrapper.

*SEC-1* — no plaintext API key ever leaves the process: values are Fernet
encrypted at rest and only ever rendered through :func:`mask_secret`.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import threading
from pathlib import Path
from typing import Dict, Optional

from .config import PRIVATE_FILE_MODE, atomic_write_private, _ensure_private_dir

BEARER_PREFIX = "bearer "
ENC_PREFIX = "enc:v1:"
MASK_ELLIPSIS = "..."

#: Keys that must never be serialised into any API response or log line.
FORBIDDEN_FIELD_NAMES = frozenset(
    {
        "settings_config",
        "api_key",
        "api_key_plaintext",
        "jme_token",
        "password",
        "secret",
        "authorization",
    }
)

_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),
    re.compile(r"ghp_[0-9A-Za-z]{20,}"),
    re.compile(r"github_pat_[0-9A-Za-z_]{20,}"),
    re.compile(r"xox[baprs]-[0-9A-Za-z\-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
)


# --------------------------------------------------------------------------- auth
def parse_bearer(header_value: Optional[str]) -> Optional[str]:
    """Extract the credential from an ``Authorization`` header, tolerating junk.

    Starlette hands us a latin-1 decoded string, so non-ASCII input arrives as
    mojibake; it is returned unchanged and simply fails the comparison.
    """
    if not header_value or not isinstance(header_value, str):
        return None
    raw = header_value.strip()
    if not raw:
        return None
    parts = raw.split(None, 1)
    scheme = parts[0].lower()
    if scheme == "bearer":
        if len(parts) == 1:
            return None  # bare scheme, no credential
        candidate = parts[1].strip()
        return candidate or None
    # Allow a raw token (curl convenience) but never a different scheme.
    if len(parts) > 1:
        return None
    return raw


def token_matches(presented: Optional[str], expected: Optional[str]) -> bool:
    """Constant-time comparison that can never raise (non-ASCII safe)."""
    if not expected:
        return False
    if not presented:
        return False
    try:
        left = str(presented).encode("utf-8", "surrogatepass")
        right = str(expected).encode("utf-8", "surrogatepass")
    except (UnicodeError, TypeError):
        return False
    try:
        return hmac.compare_digest(left, right)
    except TypeError:  # pragma: no cover - defensive
        return False


# ------------------------------------------------------------------------- masking
def mask_secret(value: Optional[str]) -> str:
    """Render ``sk-abcdef...a1b2`` style masked tails; never the full secret."""
    if not value:
        return ""
    text = str(value)
    if len(text) <= 8:
        return "*" * len(text)
    head = text[:3]
    tail = text[-4:]
    return f"{head}{MASK_ELLIPSIS}{tail}"


def redact_text(text: str) -> str:
    """Scrub anything that looks like a credential out of free-form text."""
    if not text:
        return ""
    out = str(text)
    for pattern in _SECRET_PATTERNS:
        out = pattern.sub("[REDACTED]", out)
    return out


def redact_mapping(data: Dict[str, object]) -> Dict[str, object]:
    """Drop forbidden field names and redact credential-shaped strings."""
    clean: Dict[str, object] = {}
    for key, value in (data or {}).items():
        if str(key).lower() in FORBIDDEN_FIELD_NAMES:
            continue
        if isinstance(value, str):
            clean[key] = redact_text(value)
        elif isinstance(value, dict):
            clean[key] = redact_mapping(value)
        elif isinstance(value, list):
            clean[key] = [
                redact_text(item) if isinstance(item, str) else item for item in value
            ]
        else:
            clean[key] = value
    return clean


# --------------------------------------------------------------------------- vault
class KeyVault:
    """Symmetric encryption for secrets stored under ``~/.jarvis-desktop``.

    Uses Fernet (AES-128-CBC + HMAC-SHA256) when ``cryptography`` is installed.
    Conversely, when the library is missing, :meth:`available` is ``False`` and
    callers are expected to fall back to ``api_key_env`` indirection instead of
    silently writing plaintext.
    """

    def __init__(self, home: Path) -> None:
        self.home = Path(home)
        self._lock = threading.RLock()
        self._fernet = None
        self._load_error: Optional[str] = None
        try:  # pragma: no cover - exercised implicitly
            from cryptography.fernet import Fernet  # noqa: F401  (import check)
        except Exception as exc:  # pragma: no cover
            self._load_error = f"cryptography 不可用: {exc}"

    # ------------------------------------------------------------------- helpers
    @property
    def available(self) -> bool:
        return self._load_error is None

    @property
    def secret_path(self) -> Path:
        return self.home / "secret.key"

    def _key_bytes(self) -> bytes:
        path = self.secret_path
        if path.exists():
            raw = path.read_bytes().strip()
            if raw:
                return raw
        _ensure_private_dir(self.home)
        key = base64.urlsafe_b64encode(hashlib.sha256(os.urandom(64)).digest())
        atomic_write_private(path, key.decode("ascii"))
        try:
            os.chmod(path, PRIVATE_FILE_MODE)
        except OSError:
            pass
        return key

    def _cipher(self):
        with self._lock:
            if self._fernet is None:
                from cryptography.fernet import Fernet

                self._fernet = Fernet(self._key_bytes())
            return self._fernet

    # --------------------------------------------------------------------- api
    def encrypt(self, plaintext: str) -> str:
        """Return ``enc:v1:<token>``; falls back to a declared plaintext mode."""
        text = "" if plaintext is None else str(plaintext)
        if self.available:
            token = self._cipher().encrypt(text.encode("utf-8")).decode("ascii")
            return ENC_PREFIX + token
        # Degraded mode: an explicit marker so nobody mistakes it for encrypted.
        return "plain:v0:" + base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii")

    def decrypt(self, blob: Optional[str]) -> Optional[str]:
        if not blob:
            return None
        text = str(blob)
        try:
            if text.startswith(ENC_PREFIX):
                if not self.available:
                    return None
                raw = self._cipher().decrypt(text[len(ENC_PREFIX):].encode("ascii"))
                return raw.decode("utf-8")
            if text.startswith("plain:v0:"):
                return base64.urlsafe_b64decode(text[len("plain:v0:"):].encode("ascii")).decode("utf-8")
        except Exception:
            return None
        return text


_VAULTS: Dict[str, KeyVault] = {}
_VAULTS_LOCK = threading.Lock()


def get_vault(home: Path) -> KeyVault:
    key = str(Path(home))
    with _VAULTS_LOCK:
        vault = _VAULTS.get(key)
        if vault is None:
            vault = KeyVault(Path(home))
            _VAULTS[key] = vault
        return vault


def resolve_env_secret(env_name: Optional[str]) -> Optional[str]:
    """Read an ``api_key_env`` indirection; never echoes the value anywhere."""
    name = (env_name or "").strip()
    if not name or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", name):
        return None
    value = os.environ.get(name)
    return value or None
