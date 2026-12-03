"""Adapter package: one CLI per agent, behind a single four-method protocol."""

from .base import AdapterError, AdapterInfo, BaseAdapter, RunOptions, sanitize_line
from .registry import ADAPTER_CLASSES, DEFAULT_AGENT, AdapterRegistry

__all__ = [
    "AdapterError",
    "AdapterInfo",
    "AdapterRegistry",
    "BaseAdapter",
    "RunOptions",
    "ADAPTER_CLASSES",
    "DEFAULT_AGENT",
    "sanitize_line",
]
