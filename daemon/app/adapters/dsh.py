"""DeepSeek Harness (``dsh``) adapter (``dsh headless "<task>"``).

On Windows ``dsh`` is normally a ``.cmd``/``.exe`` shim under ``%APPDATA%\\npm`` or
``%USERPROFILE%\\.local\\bin``; :func:`resolve_executable` probes those roots and
``PATHEXT`` so the adapter reports ``ready`` instead of ``missing``.
"""
from __future__ import annotations

from typing import List, Optional

from .base import BaseAdapter, RunOptions, resolve_executable


class DshAdapter(BaseAdapter):
    name = "dsh"
    label = "DeepSeek Harness"
    binary_names = ("dsh",)
    version_args = ("--version",)
    notes = "dsh headless <task>：回答单个任务并退出，适合被后台派单"

    def resolve_binary(self) -> Optional[str]:
        return resolve_executable(self.binary_names)

    def build_command(self, prompt: str, workspace: str, options: RunOptions) -> List[str]:
        argv = ["dsh"]
        profile = (options.extra or {}).get("profile")
        if isinstance(profile, str) and profile.strip():
            argv += ["--profile", profile.strip()]
        argv += ["headless", prompt]
        return argv
