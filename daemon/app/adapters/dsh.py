"""DeepSeek Harness (``dsh``) adapter (``dsh headless "<task>"``)."""
from __future__ import annotations

from typing import List

from .base import BaseAdapter, RunOptions


class DshAdapter(BaseAdapter):
    name = "dsh"
    label = "DeepSeek Harness"
    binary_names = ("dsh",)
    version_args = ("--version",)
    notes = "dsh headless <task>：回答单个任务并退出，适合被后台派单"

    def build_command(self, prompt: str, workspace: str, options: RunOptions) -> List[str]:
        argv = ["dsh"]
        profile = (options.extra or {}).get("profile")
        if isinstance(profile, str) and profile.strip():
            argv += ["--profile", profile.strip()]
        argv += ["headless", prompt]
        return argv
