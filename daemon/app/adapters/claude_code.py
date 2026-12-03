"""Claude Code CLI adapter (``claude -p <prompt>``)."""
from __future__ import annotations

from typing import List

from .base import BaseAdapter, RunOptions


class ClaudeCodeAdapter(BaseAdapter):
    name = "claude_code"
    label = "Claude Code"
    binary_names = ("claude", "claude-code")
    version_args = ("--version",)
    notes = "claude -p <prompt>（print 模式，非交互）"

    def build_command(self, prompt: str, workspace: str, options: RunOptions) -> List[str]:
        argv = ["claude", "-p", prompt]
        model = self._validated_model(options)
        if model:
            argv += ["--model", model]
        return argv
