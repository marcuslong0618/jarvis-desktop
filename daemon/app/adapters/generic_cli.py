"""Generic custom-command adapter — strictly allowlisted.

An arbitrary shell command would be a remote-code-execution hole the moment the
console becomes reachable from a phone, so this adapter refuses to run anything
that is not explicitly allowlisted:

    JARVIS_DESKTOP_GENERIC_ALLOWLIST=/usr/local/bin/my-agent,/opt/x/bin/other

Selection rules:

* with ``adapter_options.binary`` the requested path/name must resolve **and** be
  present in the allowlist (403 ``binary_not_allowed`` otherwise);
* without it, the first resolvable allowlist entry is used — deterministic, and
  visible in ``GET /api/v1/bridge/apps``.

The prompt is always a single argv element; ``shell=True`` is never used.
"""
from __future__ import annotations

import os
import re
import shutil
from typing import List, Optional

from .base import AdapterError, AdapterInfo, BaseAdapter, RunOptions

ALLOWLIST_ENV = "JARVIS_DESKTOP_GENERIC_ALLOWLIST"
#: Allow absolute paths ("/bin/echo") or bare names ("my-agent"); never globs.
SAFE_BIN_RE = re.compile(r"^[A-Za-z0-9/][A-Za-z0-9._\-/]{0,300}$")


def allowlist() -> List[str]:
    raw = os.environ.get(ALLOWLIST_ENV, "")
    return [item.strip() for item in raw.split(",") if item.strip()]


def _resolve_entry(entry: str) -> Optional[str]:
    """Resolve one allowlist entry to an executable path, or ``None``."""
    if not entry or not SAFE_BIN_RE.match(entry):
        return None
    if ".." in entry.split("/") or "\x00" in entry:
        return None
    if os.path.isabs(entry):
        return entry if (os.path.isfile(entry) and os.access(entry, os.X_OK)) else None
    return shutil.which(entry)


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
