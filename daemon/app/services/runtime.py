"""Workspace path hardening shared by the bridge engine and its routers.

A registered workspace must be an absolute path, must not contain ``..``, and no
component on the way may be a symlink/junction — checked on *every* request, so a
link created after registration is still refused. This keeps a compromised phone
client from escaping the whitelist by re-pointing a path.

Platform notes
--------------
* POSIX: a handful of root-level aliases (``/tmp`` -> ``/private/tmp`` on macOS)
  are part of the OS layout, so they are canonicalised instead of rejected.
* Windows: a workspace is ``C:\\dir``, ``D:\\dir`` or a UNC share
  (``\\\\host\\share\\dir``); relative paths and ``..`` stay refused, and
  junctions / symlinks are detected through the reparse-point attribute because
  ``os.path.islink`` does not reliably report junctions.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Optional

from ..errors import ApiError

IS_WINDOWS = os.name == "nt"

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
    if IS_WINDOWS:
        return normalized
    for alias, target in ROOT_ALIASES.items():
        if normalized == alias:
            return target
        if normalized.startswith(alias + "/"):
            return target + normalized[len(alias):]
    return normalized


def _is_reparse_point(path: str) -> bool:
    """True for symlinks and NTFS junctions (Windows) / links (POSIX)."""
    if os.path.islink(path):
        return True
    is_junction = getattr(os.path, "isjunction", None)
    if is_junction is not None:
        try:
            if is_junction(path):
                return True
        except OSError:
            pass
    if IS_WINDOWS:
        try:
            attrs = getattr(os.lstat(path), "st_file_attributes", 0)
        except OSError:
            return False
        return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))
    return False


def _has_link_component(normalized: str) -> bool:
    parts = Path(normalized).parts
    if not parts:
        return False
    current = Path(parts[0])
    for part in parts[1:]:
        current = current / part
        if _is_reparse_point(str(current)):
            return True
    return False


def _split_path_segments(raw: str) -> list:
    """Split on both separators so a POSIX-style ``..`` cannot hide on Windows."""
    return raw.replace("\\", "/").split("/")


def _is_absolute(raw: str) -> bool:
    r"""Absolute on this platform, and never an extended-length/NT-namespace path.

    ``\\?\C:\x`` and ``\\.\GLOBALROOT`` bypass normal path canonicalisation on
    Windows, so they are refused outright rather than silently resolved.
    """
    if raw.startswith(("\\\\?\\", "\\\\.\\")):
        return False
    # "C:foo" (drive-relative) is not absolute; os.path handles both platforms.
    return os.path.isabs(raw)


def real_workspace_dir(registered: str) -> str:
    raw = str(registered or "").strip()
    if not raw:
        raise ApiError(403, "path_forbidden", "工作区路径为空")
    expanded = os.path.expanduser(raw)
    if not _is_absolute(expanded):
        raise ApiError(403, "path_forbidden", "工作区路径必须是绝对路径")
    segments = _split_path_segments(expanded)
    if ".." in segments:
        raise ApiError(403, "path_forbidden", "工作区路径不能包含 ..")
    normalized = _canonical_prefix(os.path.normpath(expanded))
    if _has_link_component(normalized):
        raise ApiError(403, "path_forbidden", "工作区路径包含符号链接，已拒绝")
    if not os.path.isdir(normalized):
        raise ApiError(404, "workspace_path_missing", "工作区目录不存在")
    return os.path.realpath(normalized)


def _normalized_for_compare(path: str) -> str:
    real = os.path.realpath(path)
    return os.path.normcase(real) if IS_WINDOWS else real


def is_within(base: str, candidate: str) -> bool:
    base_real = _normalized_for_compare(base)
    candidate_real = _normalized_for_compare(candidate)
    return candidate_real == base_real or candidate_real.startswith(base_real + os.sep)


def safe_relpath(path: str, base: Optional[str] = None) -> str:
    try:
        if base:
            return os.path.relpath(path, base)
    except ValueError:
        pass
    return str(path)


__all__ = ["real_workspace_dir", "is_within", "safe_relpath", "IS_WINDOWS"]
