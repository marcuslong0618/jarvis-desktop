"""Generic custom-command adapter — strictly allowlisted.

An arbitrary shell command would be a remote-code-execution hole the moment the
console becomes reachable from a phone, so this adapter refuses to run anything
that is not explicitly allowlisted:

    JARVIS_DESKTOP_GENERIC_ALLOWLIST=/usr/local/bin/my-agent,/opt/x/bin/other
    JARVIS_DESKTOP_GENERIC_ALLOWLIST=C:\\Tools\\agent.exe,C:\\Tools\\other.cmd

Selection rules:

* with ``adapter_options.binary`` the requested path/name must resolve **and** be
  present in the allowlist (403 ``binary_not_allowed`` otherwise);
* without it, the first resolvable allowlist entry is used — deterministic, and
  visible in ``GET /api/v1/bridge/apps``.

The prompt is always a single argv element; ``shell=True`` is never used.

Windows notes: entries may be ``C:\\dir\\tool.exe``, ``C:/dir/tool.cmd`` or a bare
``tool`` resolved through ``PATH``/``PATHEXT``. The POSIX execute bit does not
exist there, so existence plus a known executable suffix is what "runnable" means.
"""
from __future__ import annotations

import os
import re
import shutil
from typing import List, Optional

from .base import AdapterError, AdapterInfo, BaseAdapter, RunOptions, is_script_shim
from .process import IS_WINDOWS

ALLOWLIST_ENV = "JARVIS_DESKTOP_GENERIC_ALLOWLIST"

#: Control characters are the real injection risk: they can smuggle a newline into a
#: log line or (on Windows) a `\r` into a command line. Everything else is decided by
#: the filesystem check below, not by a character class.
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

#: Longest path we will consider; longer than any realistic Windows path.
_MAX_ENTRY_LEN = 1024
#: Suffixes that Windows can execute (directly or through cmd.exe).
WIN_SUFFIXES = (".exe", ".cmd", ".bat", ".com", ".ps1")


def allowlist() -> List[str]:
    raw = os.environ.get(ALLOWLIST_ENV, "")
    return [item.strip() for item in raw.split(",") if item.strip()]


def _is_safe_entry(entry: str) -> bool:
    r"""Reject only what is structurally unusable; the filesystem decides the rest.

    An earlier version used a POSIX-shaped character whitelist
    (``^[A-Za-z0-9/\\][A-Za-z0-9._\-/\\:]{0,300}$``). It rejected real Windows paths:
    the 8.3 short form (``C:\\Users\\ADMINI~1\\...``), any directory with a space
    (``C:\\Program Files\\...``) or a non-ASCII user name, and UNC shares. The
    allowlist looked configured while :func:`resolved_allowlist` returned ``[]`` and
    the adapter reported itself as ``disabled``.

    Nothing here is ever shell-expanded, and an entry only becomes usable after it
    is confirmed to be an executable file, so the meaningful checks are: no control
    characters, bounded length. `..` needs no special case: an absolute path is
    validated by the existence check on its own resolved target.
    """
    if not entry or len(entry) > _MAX_ENTRY_LEN:
        return False
    if _CONTROL_RE.search(entry):
        return False
    return True


def _is_executable(path: str) -> bool:
    if not os.path.isfile(path):
        return False
    if IS_WINDOWS:
        return path.lower().endswith(WIN_SUFFIXES)
    return os.access(path, os.X_OK)


def _resolve_entry(entry: str) -> Optional[str]:
    """Resolve one allowlist entry to an executable path, or ``None``."""
    if not _is_safe_entry(entry):
        return None
    if os.path.isabs(entry):
        if _is_executable(entry):
            return entry
        if IS_WINDOWS and not entry.lower().endswith(WIN_SUFFIXES):
            for suffix in WIN_SUFFIXES:
                if _is_executable(entry + suffix):
                    return entry + suffix
        return None
    found = shutil.which(entry)
    return found or None


def resolved_allowlist() -> List[str]:
    out: List[str] = []
    for entry in allowlist():
        found = _resolve_entry(entry)
        if found and found not in out:
            out.append(found)
    return out


class GenericCliAdapter(BaseAdapter):
    name = "generic_cli"
    label = "自定义 CLI"
    binary_names = ()
    version_args = ("--version",)
    notes = f"需在 {ALLOWLIST_ENV} 中显式登记可执行文件；可用 adapter_options.binary 选择其一"

    def __init__(self, binary: Optional[str] = None) -> None:
        #: Test/embedding hook: an explicitly injected binary is always allowed.
        self._binary = binary

    # ------------------------------------------------------------------ discovery
    def resolve_binary(self) -> Optional[str]:
        if self._binary:
            return self._binary
        entries = resolved_allowlist()
        return entries[0] if entries else None

    def allowed_binaries(self) -> List[str]:
        entries = resolved_allowlist()
        if self._binary and self._binary not in entries:
            entries.insert(0, self._binary)
        return entries

    def discover(self) -> AdapterInfo:
        binary = self.resolve_binary()
        if not binary:
            return AdapterInfo(
                name=self.name,
                label=self.label,
                available=False,
                path=None,
                version=None,
                status="disabled",
                reason=f"未配置 {ALLOWLIST_ENV} 白名单，适配器已停用",
                binary_names=(),
                notes=self.notes,
            )
        return AdapterInfo(
            name=self.name,
            label=self.label,
            available=True,
            path=binary,
            version=None,
            status="ready",
            reason=None,
            binary_names=tuple(self.allowed_binaries()[:8]),
            notes=self.notes,
        )

    def is_available(self) -> bool:
        return self.resolve_binary() is not None

    # -------------------------------------------------------------------- command
    def select_binary(self, options: RunOptions) -> str:
        requested = str((options.extra or {}).get("binary") or "").strip()
        allowed = self.allowed_binaries()
        if requested:
            resolved = _resolve_entry(requested)
            if not resolved or resolved not in allowed:
                raise AdapterError(
                    "binary_not_allowed",
                    f"{requested} 不在 {ALLOWLIST_ENV} 白名单中",
                    403,
                )
            return resolved
        if not allowed:
            raise AdapterError("agent_unavailable", "自定义 CLI 未配置白名单", 503)
        return allowed[0]

    def build_command(self, prompt: str, workspace: str, options: RunOptions) -> List[str]:
        return [self.select_binary(options), prompt]


__all__ = [
    "ALLOWLIST_ENV",
    "GenericCliAdapter",
    "allowlist",
    "resolved_allowlist",
    "is_script_shim",
    "_resolve_entry",
]
