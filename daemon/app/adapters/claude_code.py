"""Claude Code CLI adapter (``claude -p <prompt>``).

On Windows the CLI is a Node shim, so ``claude.cmd`` is the real entry point;
``claude`` (the POSIX wrapper) is kept first for macOS/Linux compatibility.
"""
from __future__ import annotations

from typing import List, Optional

from .base import BaseAdapter, RunOptions, resolve_executable


class ClaudeCodeAdapter(BaseAdapter):
    name = "claude_code"
    label = "Claude Code"
    binary_names = ("claude", "claude-code")
    version_args = ("--version",)
    notes = "claude -p <prompt>（print 模式，非交互）"

    def resolve_binary(self) -> Optional[str]:
        return resolve_executable(self.binary_names)

    def build_command(self, prompt: str, workspace: str, options: RunOptions) -> List[str]:
        argv = ["claude", "-p", prompt]
        model = self._validated_model(options)
        if model:
            argv += ["--model", model]
        return argv
