"""Local configuration for the Jarvis Desktop daemon.

Everything lives under ``~/.jarvis-desktop`` (override with
``JARVIS_DESKTOP_HOME``), never inside the repository. On Windows that resolves to
``%USERPROFILE%\\.jarvis-desktop``:

    config.json   non-secret settings + the (encrypted) JME token
    models.json   provider/model registry (API keys Fernet-encrypted)
    secret.key    32 random bytes used by the Fernet vault (mode 0600 on POSIX)
    audit.jsonl   append-only audit trail of memory mutations
    token         the console/API bearer token, written mode 0600 on POSIX

The file is written atomically and always ``0600`` on POSIX so a mistake can never
publish a secret to the public repository or to another local user. Windows has no
POSIX permission bits — NTFS ACLs already deny other users access to a profile
directory, so ``chmod`` there is a tolerated no-op rather than an error.
"""
from __future__ import annotations

import json
import os
import secrets
import socket
import tempfile
import threading
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 7890
DEFAULT_JME_BASE_URL = "http://127.0.0.1:8000"
DEFAULT_USD_TO_CNY = 7.20
DEFAULT_BUDGET_DAILY_USD = 5.0
DEFAULT_BUDGET_MONTHLY_USD = 100.0
#: Hosts the V1 daemon may bind by default. Anything else is clamped back to loopback.
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
#: The only other value a config may bind, and only with an explicit opt-in env var.
LAN_HOST = "0.0.0.0"
ALLOW_LAN_ENV = "JARVIS_DESKTOP_ALLOW_LAN"
#: What ``start-win.ps1`` sets so a manual ``python -m app`` reuses the same bind.
BIND_HOST_ENV = "JARVIS_DESKTOP_BIND_HOST"

CONFIG_FILENAME = "config.json"
MODELS_FILENAME = "models.json"
SECRET_FILENAME = "secret.key"
AUDIT_FILENAME = "audit.jsonl"
TOKEN_FILENAME = "token"
PRIVATE_FILE_MODE = 0o600
PRIVATE_DIR_MODE = 0o700


def _expand(value: str) -> str:
    return os.path.expanduser(str(value))


class ConfigError(Exception):
    """Raised when the on-disk configuration cannot be used."""


@dataclass
class WorkspaceEntry:
    """One whitelisted workspace the bridge engine is allowed to touch."""

    id: str
    name: str
    path: str
    default_agent: str = "opencode"

    @classmethod
    def from_any(cls, raw: Any) -> "WorkspaceEntry":
        if isinstance(raw, WorkspaceEntry):
            return raw
        if isinstance(raw, str):
            path = _expand(raw)
            return cls(id=_slug(path), name=Path(path).name or path, path=path)
        if isinstance(raw, dict):
            path = _expand(raw.get("path") or "")
            return cls(
                id=str(raw.get("id") or _slug(path)),
                name=str(raw.get("name") or Path(path).name or path),
                path=path,
                default_agent=str(raw.get("default_agent") or "opencode"),
            )
        raise ConfigError("allowed_workspaces 条目必须是字符串或对象")

    def to_dict(self) -> Dict[str, str]:
        return asdict(self)


def _slug(path: str) -> str:
    import re

    base = Path(path).name or "workspace"
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", base).strip("-").lower()
    return slug or "workspace"


@dataclass
class DesktopConfig:
    device_name: str = "jarvis-desktop"
    node_id: str = ""
    listen_host: str = DEFAULT_HOST
    listen_port: int = DEFAULT_PORT
    api_token: str = ""
    jme_base_url: str = DEFAULT_JME_BASE_URL
    jme_token_enc: str = ""
    linux_hub_url: str = ""
    allowed_workspaces: List[WorkspaceEntry] = field(default_factory=list)
    budget_daily_usd: float = DEFAULT_BUDGET_DAILY_USD
    budget_monthly_usd: float = DEFAULT_BUDGET_MONTHLY_USD
    usd_to_cny_rate: float = DEFAULT_USD_TO_CNY
    cc_switch_db_path: str = "~/.cc-switch/cc-switch.db"
    jme_timeout_seconds: float = 10.0

    # ---------------------------------------------------------------- helpers
    def workspace(self, workspace_id: str) -> Optional[WorkspaceEntry]:
        for entry in self.allowed_workspaces:
            if entry.id == workspace_id:
                return entry
        return None

    def public_dict(self, jme_token_masked: str = "") -> Dict[str, Any]:
        """Never leaks the bearer token nor the JME token."""
        return {
            "device_name": self.device_name,
            "node_id": self.node_id,
            "listen_host": self.listen_host,
            "listen_port": self.listen_port,
            "jme_base_url": self.jme_base_url,
            "jme_token_masked": jme_token_masked,
            "linux_hub_url": self.linux_hub_url,
            "allowed_workspaces": [w.to_dict() for w in self.allowed_workspaces],
            "budget_daily_usd": self.budget_daily_usd,
            "budget_monthly_usd": self.budget_monthly_usd,
            "usd_to_cny_rate": self.usd_to_cny_rate,
            "cc_switch_db_path": self.cc_switch_db_path,
            "desktop_home": str(desktop_home()),
        }

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["allowed_workspaces"] = [w.to_dict() for w in self.allowed_workspaces]
        return data

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "DesktopConfig":
        known = {f for f in cls.__dataclass_fields__}
        data = {k: v for k, v in (raw or {}).items() if k in known}
        workspaces = data.pop("allowed_workspaces", [])
        cfg = cls(**data)
        cfg.allowed_workspaces = [WorkspaceEntry.from_any(w) for w in (workspaces or [])]
        cfg.allowed_workspaces = cfg.allowed_workspaces[:64]
        return cfg

    def sanitized(self) -> "DesktopConfig":
        """Clamp values so a hand-edited config can never open the console to the LAN.

        ``0.0.0.0`` is accepted *only* when ``JARVIS_DESKTOP_ALLOW_LAN=1`` is set, which
        is what the Windows one-click launcher does (a phone on the same Wi-Fi has to
        reach the daemon to claim a pairing code). Everything else is loopback.
        """
        allowed_hosts = list(LOOPBACK_HOSTS)
        if os.environ.get(ALLOW_LAN_ENV) == "1":
            allowed_hosts.append(LAN_HOST)
        if self.listen_host not in allowed_hosts:
            self.listen_host = DEFAULT_HOST
        if not (1 <= int(self.listen_port or 0) <= 65535):
            self.listen_port = DEFAULT_PORT
        self.budget_daily_usd = max(0.0, float(self.budget_daily_usd or 0.0))
        self.budget_monthly_usd = max(0.0, float(self.budget_monthly_usd or 0.0))
        if self.usd_to_cny_rate <= 0:
            self.usd_to_cny_rate = DEFAULT_USD_TO_CNY
        return self


def desktop_home() -> Path:
    """``~/.jarvis-desktop`` (``%USERPROFILE%\\.jarvis-desktop`` on Windows)."""
    override = os.environ.get("JARVIS_DESKTOP_HOME")
    if override:
        return Path(_expand(override))
    return Path(_expand("~/.jarvis-desktop"))


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, PRIVATE_DIR_MODE)
    except (OSError, NotImplementedError):
        pass


def _restrict_permissions(path: str) -> None:
    """Apply ``0600`` where the OS can express it; a no-op on Windows."""
    try:
        os.chmod(path, PRIVATE_FILE_MODE)
    except (OSError, NotImplementedError):
        pass


def atomic_write_private(path: Path, data: str) -> None:
    """Write ``data`` to ``path`` with mode 0600 and an atomic replace.

    ``os.replace`` is atomic on NTFS too, so the Windows path keeps the same
    no-half-written-file guarantee; only the permission step degrades.
    """
    _ensure_private_dir(path.parent)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        _restrict_permissions(tmp_name)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class ConfigStore:
    """Thread-safe holder for the on-disk configuration."""

    def __init__(self, home: Optional[Path] = None) -> None:
        self.home = Path(home) if home else desktop_home()
        self._lock = threading.RLock()
        self._config = DesktopConfig()
        self.bootstrap()

    # ------------------------------------------------------------------ paths
    @property
    def config_path(self) -> Path:
        return self.home / CONFIG_FILENAME

    @property
    def models_path(self) -> Path:
        return self.home / MODELS_FILENAME

    @property
    def audit_path(self) -> Path:
        return self.home / AUDIT_FILENAME

    @property
    def secret_path(self) -> Path:
        return self.home / SECRET_FILENAME

    # ------------------------------------------------------------------- load
    def bootstrap(self) -> DesktopConfig:
        """Create the home dir and a first-run config/token when missing."""
        _ensure_private_dir(self.home)
        raw: Dict[str, Any] = {}
        if self.config_path.exists():
            try:
                raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise ConfigError(f"无法解析 {self.config_path}: {exc}") from exc
            if not isinstance(raw, dict):
                raise ConfigError(f"{self.config_path} 必须是 JSON 对象")
        cfg = DesktopConfig.from_dict(raw)
        changed = False
        if not cfg.node_id:
            cfg.node_id = uuid.uuid4().hex
            changed = True
        if not cfg.device_name:
            cfg.device_name = _default_device_name()
            changed = True
        env_token = os.environ.get("JARVIS_DESKTOP_TOKEN")
        if env_token:
            cfg.api_token = env_token
            changed = True
        elif not cfg.api_token:
            cfg.api_token = secrets.token_urlsafe(32)
            changed = True
        if os.environ.get("JARVIS_DESKTOP_PORT"):
            try:
                cfg.listen_port = int(os.environ["JARVIS_DESKTOP_PORT"])
                changed = True
            except ValueError:
                pass
        bind_override = (os.environ.get(BIND_HOST_ENV) or "").strip()
        if bind_override:
            cfg.listen_host = bind_override
            changed = True
        if os.environ.get("JARVIS_DESKTOP_JME_BASE_URL"):
            cfg.jme_base_url = os.environ["JARVIS_DESKTOP_JME_BASE_URL"]
            changed = True
        cfg = cfg.sanitized()
        self._config = cfg
        if changed or not self.config_path.exists():
            self.save()
        self._write_token_file(cfg.api_token)
        return cfg

    def _write_token_file(self, token: str) -> None:
        atomic_write_private(self.home / TOKEN_FILENAME, token + "\n")

    def _default_device_name_fallback(self) -> str:
        return _default_device_name()

    # ------------------------------------------------------------------- read
    @property
    def config(self) -> DesktopConfig:
        with self._lock:
            return self._config

    # ------------------------------------------------------------------ write
    def save(self) -> None:
        with self._lock:
            atomic_write_private(
                self.config_path,
                json.dumps(self._config.to_dict(), indent=2, ensure_ascii=False) + "\n",
            )

    def update(self, patch: Dict[str, Any]) -> DesktopConfig:
        """Apply a partial update and persist it. Unknown keys are ignored."""
        with self._lock:
            data = self._config.to_dict()
            for key, value in (patch or {}).items():
                if key in ("api_token", "jme_token_masked", "desktop_home", "node_id"):
                    continue
                if key == "allowed_workspaces":
                    data[key] = [WorkspaceEntry.from_any(w).to_dict() for w in (value or [])]
                elif key in data:
                    data[key] = value
            self._config = DesktopConfig.from_dict(data).sanitized()
            self.save()
            return self._config

    def set_jme_token(self, plaintext: Optional[str]) -> None:
        """Store the JME token encrypted (or clear it when ``None``/empty)."""
        from .security import get_vault

        with self._lock:
            if plaintext is None or str(plaintext).strip() == "":
                self._config.jme_token_enc = ""
            else:
                self._config.jme_token_enc = get_vault(self.home).encrypt(str(plaintext).strip())
            self.save()

    def jme_token(self) -> str:
        from .security import get_vault

        with self._lock:
            blob = self._config.jme_token_enc
        if not blob:
            return ""
        return get_vault(self.home).decrypt(blob) or ""


def _default_device_name() -> str:
    try:
        host = socket.gethostname().split(".")[0].strip()
    except OSError:
        host = ""
    if not host:
        return "jarvis-desktop"
    return host[:64]
