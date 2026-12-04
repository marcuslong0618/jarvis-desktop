"""OpenCode CLI adapter (``opencode run <message>``).

Discovery order is identical on every platform — ``PATH`` first — and only the
Windows fallback differs: the desktop app installs its CLI under
``%LOCALAPPDATA%\\Programs\\ai.opencode.desktop\\resources\\opencode-cli.exe`` and
``npm i -g`` leaves ``opencode.cmd`` / ``opencode.ps1`` shims in ``%APPDATA%\\npm``.
Those roots are expanded from the environment at discovery time; no username is
ever hardcoded.
"""
from __future__ import annotations

from typing import List, Optional

from .base import BaseAdapter, RunOptions, resolve_executable


class OpencodeAdapter(BaseAdapter):
    name = "opencode"
    label = "OpenCode"
    binary_names = ("opencode", "opencode-cli")
    version_args = ("--version",)
    notes = "opencode run <message…>，在本机会话内以非交互方式执行"

    def resolve_binary(self) -> Optional[str]:
        return resolve_executable(self.binary_names)

    def build_command(self, prompt: str, workspace: str, options: RunOptions) -> List[str]:
        argv = ["opencode", "run"]
        model = self._validated_model(options)
        if model:
            argv += ["--model", model]
        argv.append(prompt)
        return argv
