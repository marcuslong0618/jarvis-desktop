"""Unified adapter protocol: ``discover`` / ``start`` / ``stream`` / ``cancel``.

An adapter never touches the bridge engine's state machine. It only knows how to
(a) find its CLI on this Mac, (b) build an argv that can never be shell-expanded,
(c) spawn it in its own process group, (d) yield interleaved stdout/stderr lines,
and (e) tear the whole process tree down. That split is what makes the PB-1 fix
possible: exit status is *only* read from ``Popen.wait()`` by the engine, never
inferred from anything an adapter streams.
"""
from __future__ import annotations

import os
import queue
import re
import shutil
import signal
import subprocess
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/\-]{0,119}$")
MAX_LINE_LEN = 4000
DISCOVER_TIMEOUT = 8.0


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def sanitize_line(line: str, limit: int = MAX_LINE_LEN) -> str:
    """Remove ANSI escapes/control bytes and clamp length (no log injection)."""
    cleaned = CONTROL_RE.sub("", strip_ansi(line)).replace("\r", "").rstrip("\n")
    if len(cleaned) > limit:
        cleaned = cleaned[:limit] + "…"
    return cleaned


@dataclass
class AdapterInfo:
    name: str
    label: str
    available: bool
    path: Optional[str]
    version: Optional[str]
    status: str
    reason: Optional[str] = None
    binary_names: Tuple[str, ...] = ()
    notes: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "available": self.available,
            "path": self.path,
            "version": self.version,
            "status": self.status,
            "reason": self.reason,
            "binary_names": list(self.binary_names),
            "notes": self.notes,
        }


@dataclass
class RunOptions:
    """Per-run knobs; every value is validated before it reaches argv."""

    model: Optional[str] = None
    reasoning_effort: Optional[str] = None
    extra: Dict[str, Any] = field(default_factory=dict)


class AdapterError(Exception):
    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


class BaseAdapter:
    """Shared implementation of the four-method protocol."""

    name: str = "base"
    label: str = "Base"
    binary_names: Tuple[str, ...] = ()
    version_args: Tuple[str, ...] = ("--version",)
    notes: str = ""

    # ----------------------------------------------------------------- discover
    def resolve_binary(self) -> Optional[str]:
        for candidate in self.binary_names:
            found = shutil.which(candidate)
            if found:
                return found
        return None

    def read_version(self, binary: str) -> Optional[str]:
        try:
            completed = subprocess.run(
                [binary, *self.version_args],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=DISCOVER_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        text = sanitize_line(completed.stdout.decode("utf-8", "replace").strip().splitlines()[0] if completed.stdout else "")
        return text[:120] or None

    def discover(self) -> AdapterInfo:
        binary = self.resolve_binary()
        if not binary:
            return AdapterInfo(
                name=self.name,
                label=self.label,
                available=False,
                path=None,
                version=None,
                status="missing",
                reason="本机未安装该 CLI",
                binary_names=self.binary_names,
                notes=self.notes,
            )
        version = self.read_version(binary)
        return AdapterInfo(
            name=self.name,
            label=self.label,
            available=True,
            path=binary,
            version=version,
            status="ready",
            reason=None,
            binary_names=self.binary_names,
            notes=self.notes,
        )

    def is_available(self) -> bool:
        return self.resolve_binary() is not None

    # -------------------------------------------------------------- build argv
    def _validated_model(self, options: RunOptions) -> Optional[str]:
        model = (options.model or "").strip()
        if not model:
            return None
        if not MODEL_NAME_RE.match(model):
            raise AdapterError("invalid_model", "model 名称非法")
        return model

    def build_command(self, prompt: str, workspace: str, options: RunOptions) -> List[str]:
        raise NotImplementedError

    # ------------------------------------------------------------------- spawn
    def start(
        self,
        prompt: str,
        workspace: str,
        options: RunOptions,
        env: Optional[Dict[str, str]] = None,
        binary: Optional[str] = None,
    ) -> subprocess.Popen:
        path = binary or self.resolve_binary()
        if not path:
            raise AdapterError("agent_unavailable", f"{self.label} 未安装", 503)
        argv = self.build_command(prompt, workspace, options)
        # Never clobber an argv[0] that already names a concrete executable: the
        # generic adapter selects among several allowlisted binaries and must not
        # be silently redirected to the first one.
        if not os.path.isabs(argv[0]):
            argv[0] = path
        child_env = dict(os.environ if env is None else env)
        child_env.setdefault("LANG", "en_US.UTF-8")
        child_env.setdefault("LC_ALL", "en_US.UTF-8")
        child_env["PYTHONUNBUFFERED"] = "1"
        return subprocess.Popen(
            argv,
            cwd=workspace,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=child_env,
            start_new_session=True,  # own process group -> killpg can nuke the tree
            bufsize=0,
            close_fds=True,
        )

    # ------------------------------------------------------------------ stream
    def stream(self, process: subprocess.Popen, stop: Optional[threading.Event] = None) -> Iterable[Tuple[str, str]]:
        """Yield ``("stdout"|"stderr", line)`` until both pipes hit EOF.

        Lines are sanitized: a child cannot inject ANSI control sequences or a
        forged newline-delimited protocol frame into our event log.
        """
        events: "queue.Queue[Optional[Tuple[str, str]]]" = queue.Queue(maxsize=1024)

        def pump(pipe: Any, channel: str) -> None:
            try:
                if pipe is None:
                    return
                for raw in iter(pipe.readline, b""):
                    if stop is not None and stop.is_set():
                        break
                    line = sanitize_line(raw.decode("utf-8", "replace"))
                    try:
                        events.put((channel, line), timeout=0.5)
                    except queue.Empty:
                        continue
            except (OSError, ValueError):
                pass
            finally:
                try:
                    events.put((channel, None), timeout=1.0)  # type: ignore[arg-type]
                except queue.Empty:
                    pass

        threads = [
            threading.Thread(target=pump, args=(process.stdout, "stdout"), daemon=True),
            threading.Thread(target=pump, args=(process.stderr, "stderr"), daemon=True),
        ]
        for thread in threads:
            thread.start()
        open_channels = 2
        while open_channels:
            if stop is not None and stop.is_set():
                break
            try:
                item = events.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is None:
                continue
            channel, line = item
            if line is None:
                open_channels -= 1
                continue
            yield channel, line
        for thread in threads:
            thread.join(timeout=0.5)

    # ------------------------------------------------------------------ cancel
    def cancel(self, process: subprocess.Popen, grace: float = 3.0) -> None:
        """Terminate the whole process group (``os.killpg``), escalating to SIGKILL."""
        if process.poll() is not None:
            return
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
