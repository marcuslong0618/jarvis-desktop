"""Adapter registry: the single place the bridge engine discovers agents."""
from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional

from .base import AdapterError, AdapterInfo, BaseAdapter
from .claude_code import ClaudeCodeAdapter
from .codex import CodexAdapter
from .dsh import DshAdapter
from .generic_cli import GenericCliAdapter
from .opencode import OpencodeAdapter

ADAPTER_CLASSES: Dict[str, Any] = {
    "opencode": OpencodeAdapter,
    "dsh": DshAdapter,
    "codex": CodexAdapter,
    "claude_code": ClaudeCodeAdapter,
    "generic_cli": GenericCliAdapter,
}

DEFAULT_AGENT = "opencode"


class AdapterRegistry:
    """Caches discovery for a short time so ``GET /bridge/apps`` stays fast."""

    def __init__(self, adapters: Optional[Dict[str, BaseAdapter]] = None, cache_seconds: float = 30.0) -> None:
        self._adapters: Dict[str, BaseAdapter] = adapters or {
            name: cls() for name, cls in ADAPTER_CLASSES.items()
        }
        self._cache_seconds = float(cache_seconds)
        self._cached_at = 0.0
        self._cached: List[AdapterInfo] = []
        self._lock = threading.Lock()

    def names(self) -> List[str]:
        return list(self._adapters.keys())

    def get(self, name: str) -> BaseAdapter:
        adapter = self._adapters.get(str(name or "").strip())
        if adapter is None:
            raise AdapterError("unknown_agent", "未知的 agent 类型")
        return adapter

    def discover(self, *, refresh: bool = False) -> List[AdapterInfo]:
        import time

        with self._lock:
            now = time.monotonic()
            if not refresh and self._cached and (now - self._cached_at) < self._cache_seconds:
                return list(self._cached)
            infos = []
            for adapter in self._adapters.values():
                try:
                    infos.append(adapter.discover())
                except Exception as exc:  # discovery must never break the endpoint
                    infos.append(
                        AdapterInfo(
                            name=adapter.name,
                            label=adapter.label,
                            available=False,
                            path=None,
                            version=None,
                            status="error",
                            reason=f"探测失败: {exc}"[:200],
                        )
                    )
            infos.sort(key=lambda info: (not info.available, info.name))
            self._cached = infos
            self._cached_at = now
            return list(infos)

    def detect(self, name: str) -> AdapterInfo:
        """Discover exactly the requested adapter (no full-registry scan)."""
        adapter = self._adapters.get(str(name or "").strip())
        if adapter is None:
            raise AdapterError("unknown_agent", "未知的 agent 类型")
        return adapter.discover()
