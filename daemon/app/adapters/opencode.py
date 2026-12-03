"""OpenCode CLI adapter (``opencode run <message>``)."""
from __future__ import annotations

from typing import List

from .base import BaseAdapter, RunOptions


class OpencodeAdapter(BaseAdapter):
    name = "opencode"
    label = "OpenCode"
    binary_names = ("opencode",)
    version_args = ("--version",)
    notes = "opencode run <message…>，在本机会话内以非交互方式执行"

    def build_command(self, prompt: str, workspace: str, options: RunOptions) -> List[str]:
        argv = ["opencode", "run"]
        model = self._validated_model(options)
        if model:
            argv += ["--model", model]
        argv.append(prompt)
        return argv
