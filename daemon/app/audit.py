"""Append-only audit trail (``~/.jarvis-desktop/audit.jsonl``).

Every memory mutation proxied to JME is recorded locally before the response is
returned, so the operator can always answer "who deleted what, when". Records
are redacted and the file is created ``0600``.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import PRIVATE_FILE_MODE, atomic_write_private
from .security import redact_mapping


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class AuditLog:
    """Thread-safe JSONL writer with a bounded tail reader."""

    def __init__(self, path: Path, max_bytes: int = 8 * 1024 * 1024) -> None:
        self.path = Path(path)
        self.max_bytes = int(max_bytes)
        self._lock = threading.Lock()

    def append(self, action: str, **fields: Any) -> Dict[str, Any]:
        record: Dict[str, Any] = {"ts": _utc_now(), "action": str(action)}
        record.update(redact_mapping(dict(fields)))
        line = json.dumps(record, ensure_ascii=False, default=str)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            new_file = not self.path.exists()
            if not new_file:
                try:
                    if self.path.stat().st_size > self.max_bytes:
                        os.replace(self.path, self.path.with_suffix(".jsonl.1"))
                        new_file = True
                except OSError:
                    pass
            with open(self.path, "a", encoding="utf-8") as handle:
                if new_file:
                    try:
                        os.chmod(self.path, PRIVATE_FILE_MODE)
                    except (OSError, NotImplementedError):
                        pass
                handle.write(line + "\n")
        return record

    def tail(self, limit: int = 50) -> List[Dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        if not self.path.exists():
            return []
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                lines = handle.readlines()[-limit:]
        except OSError:
            return []
        out: List[Dict[str, Any]] = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                out.append(parsed)
        out.reverse()
        return out


def write_audit(path: Optional[Path], action: str, **fields: Any) -> None:
    if path is None:
        return
    AuditLog(path).append(action, **fields)


__all__ = ["AuditLog", "write_audit", "atomic_write_private"]
