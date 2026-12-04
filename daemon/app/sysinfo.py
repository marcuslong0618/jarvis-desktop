"""Platform identity reported by the daemon (single source of truth).

The daemon used to hardcode ``"darwin"`` in three responses, which made a Windows
run *look* like a Mac run to the console and to the phone. Every surface now reads
the real value from here:

    darwin / win32 / linux
"""
from __future__ import annotations

import os
import platform
import sys
from typing import Any, Dict

IS_WINDOWS = os.name == "nt"


def platform_name() -> str:
    """The value the mobile app and console branch on: ``win32`` / ``darwin`` / ``linux``."""
    name = sys.platform
    if name.startswith("win"):
        return "win32"
    if name == "darwin":
        return "darwin"
    if name.startswith("linux"):
        return "linux"
    return name


def platform_label() -> str:
    return {"win32": "Windows", "darwin": "macOS", "linux": "Linux"}.get(platform_name(), platform_name())


def refuses_permission_bits() -> bool:
    """True where ``chmod(0o600)`` cannot express privacy (Windows ACLs instead)."""
    return IS_WINDOWS


def runtime_info() -> Dict[str, Any]:
    return {
        "platform": platform_name(),
        "platform_label": platform_label(),
        "python": platform.python_version(),
        "machine": platform.machine(),
    }


__all__ = ["IS_WINDOWS", "platform_name", "platform_label", "refuses_permission_bits", "runtime_info"]
