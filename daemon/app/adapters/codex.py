"""Codex CLI adapter (``codex exec <prompt>``)."""
from __future__ import annotations

from typing import List, Optional

from .base import BaseAdapter, RunOptions, resolve_executable


class CodexAdapter(BaseAdapter):
    name = "codex"
    label = "Codex CLI"
    binary_names = ("codex",)
    version_args = ("--version",)
    notes = "codex exec <prompt>；本机未安装时状态显示 missing"

    def resolve_binary(self) -> Optional[str]:
        return resolve_executable(self.binary_names)

    def build_command(self, prompt: str, workspace: str, options: RunOptions) -> List[str]:
        argv = ["codex", "exec"]
        model = self._validated_model(options)
        if model:
            argv += ["--model", model]
        argv.append(prompt)
        return argv
