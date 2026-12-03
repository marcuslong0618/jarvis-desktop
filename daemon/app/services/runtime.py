"""Workspace path hardening shared by the bridge engine and its routers.

A registered workspace must be an absolute path, must not contain ``..``, and no
component on the way may be a symlink/junction — checked on *every* request, so a
link created after registration is still refused. This keeps a compromised phone
client from escaping the whitelist by re-pointing a path.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from ..errors import ApiError

#: macOS ships these root-level aliases as symlinks (/tmp -> /private/tmp). They are
#: part of the OS layout, not something a user or attacker introduced, so they are
#: canonicalised instead of rejected. Any symlink *below* the root is still refused.
ROOT_ALIASES = {
    "/tmp": "/private/tmp",
    "/var": "/private/var",
    "/etc": "/private/etc",
}


def _canonical_prefix(normalized: str) -> str:
    """Map a documented root alias to its real location; leave everything else alone."""
    for alias, target in ROOT_ALIASES.items():
        if normalized == alias:
            return target
        if normalized.startswith(alias + "/"):
            return target + normalized[len(alias):]
    return normalized


def _has_link_component(normalized: str) -> bool:
    parts = Path(normalized).parts
    if not parts:
        return False
    current = Path(parts[0])
    for part in parts[1:]:
        current = current / part
        if os.path.islink(str(current)):
            return True
        is_junction = getattr(os.path, "isjunction", None)
        if is_junction and is_junction(str(current)):
            return True
    return False


def real_workspace_dir(registered: str) -> str:
    raw = str(registered or "").strip()
    if not raw:
        raise ApiError(403, "path_forbidden", "工作区路径为空")
    expanded = os.path.expanduser(raw)
    if not os.path.isabs(expanded):
        raise ApiError(403, "path_forbidden", "工作区路径必须是绝对路径")
    segments = expanded.replace("\\", "/").split("/")
    if ".." in segments:
        raise ApiError(403, "path_forbidden", "工作区路径不能包含 ..")
    normalized = _canonical_prefix(os.path.normpath(expanded))
    if _has_link_component(normalized):
        raise ApiError(403, "path_forbidden", "工作区路径包含符号链接，已拒绝")
    if not os.path.isdir(normalized):
        raise ApiError(404, "workspace_path_missing", "工作区目录不存在")
    return os.path.realpath(normalized)


def is_within(base: str, candidate: str) -> bool:
    base_real = os.path.realpath(base)
    candidate_real = os.path.realpath(candidate)
    return candidate_real == base_real or candidate_real.startswith(base_real + os.sep)


def safe_relpath(path: str, base: Optional[str] = None) -> str:
    try:
        if base:
            return os.path.relpath(path, base)
    except ValueError:
        pass
    return str(path)
