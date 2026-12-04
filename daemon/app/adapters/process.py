"""Cross-platform process-group control used by every adapter and the engine.

The bridge engine never trusts child output (PB-1), and it must be able to tear
down a *whole tree* on both platforms:

* POSIX — spawn with ``start_new_session=True`` and signal the process group with
  ``os.killpg`` (SIGTERM, then SIGKILL);
* Windows — spawn with ``CREATE_NEW_PROCESS_GROUP`` and reap the tree with
  ``taskkill /PID <pid> /T /F``, falling back to ``proc.terminate()`` /
  ``proc.kill()`` when ``taskkill`` is unavailable.

Everything platform-specific lives in this one module so an adapter (or a test)
never needs its own ``if os.name == "nt"`` branch.
"""
from __future__ import annotations

import os
import signal
import subprocess
from typing import Any, Dict, List, Optional

IS_WINDOWS = os.name == "nt"

#: ``taskkill`` can hang behind a modal dialog on a wedged child; never wait long.
TASKKILL_TIMEOUT = 10.0


def popen_kwargs() -> Dict[str, Any]:
    """Platform-correct "own process group" spawn flags for :class:`subprocess.Popen`."""
    if IS_WINDOWS:
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)}
    return {"start_new_session": True}


def _taskkill(pid: int) -> bool:
    """Kill a Windows process tree. Returns ``True`` when ``taskkill`` reported success."""
    try:
        completed = subprocess.run(
            ["taskkill", "/PID", str(int(pid)), "/T", "/F"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=TASKKILL_TIMEOUT,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return False
    return completed.returncode == 0


def terminate_tree(process: subprocess.Popen, grace: float = 3.0) -> None:
    """Terminate ``process`` and every descendant, then swallow any OS error."""
    if process is None:
        return
    try:
        if process.poll() is not None:
            return
    except OSError:
        return

    if IS_WINDOWS:
        pid = getattr(process, "pid", None)
        if pid:
            if _taskkill(pid):
                try:
                    process.wait(timeout=grace)
                    return
                except subprocess.TimeoutExpired:
                    pass
        # taskkill missing / refused: fall back to the single process.
        try:
            process.terminate()
            process.wait(timeout=grace)
            return
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            process.kill()
        except OSError:
            pass
        return

    pgid: Optional[int]
    try:
        pgid = os.getpgid(process.pid)
    except OSError:
        pgid = None
    if pgid is not None:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(pgid, sig)
            except OSError:
                break
            try:
                process.wait(timeout=grace)
                return
            except subprocess.TimeoutExpired:
                continue
    try:
        process.terminate()
        process.wait(timeout=grace)
    except (OSError, subprocess.TimeoutExpired):
        try:
            process.kill()
        except OSError:
            pass


def pid_alive(pid: int) -> bool:
    """Best-effort liveness probe that never raises (used by cancel tests/tooling)."""
    try:
        value = int(pid)
    except (TypeError, ValueError):
        return False
    # 0 is a valid Windows PID (System Idle Process) and tasklist happily reports it,
    # so it must be rejected up front rather than substring-matched.
    if value <= 0:
        return False
    if IS_WINDOWS:
        try:
            completed = subprocess.run(
                ["tasklist", "/FI", f"PID eq {value}", "/NH", "/FO", "CSV"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=10.0,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError, ValueError):
            return False
        out = completed.stdout.decode("utf-8", "replace")
        for line in out.splitlines():
            fields = [part.strip().strip('"') for part in line.split('","')]
            if len(fields) >= 2 and fields[1] == str(value):
                return True
        return False
    try:
        os.kill(value, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


__all__ = ["IS_WINDOWS", "popen_kwargs", "terminate_tree", "pid_alive"]
