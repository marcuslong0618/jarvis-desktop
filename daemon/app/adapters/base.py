"""Unified adapter protocol: ``discover`` / ``start`` / ``stream`` / ``cancel``.

An adapter never touches the bridge engine's state machine. It only knows how to
(a) find its CLI on this machine, (b) build an argv that can never be shell-expanded,
(c) spawn it in its own process group, (d) yield interleaved stdout/stderr lines,
and (e) tear the whole process tree down. That split is what makes the PB-1 fix
possible: exit status is *only* read from ``Popen.wait()`` by the engine, never
inferred from anything an adapter streams.

Windows compatibility (DESKTOP-WIN-QR-V1)
-----------------------------------------
* ``discover`` accepts ``.exe`` / ``.cmd`` / ``.bat`` / ``.ps1`` shims by probing
  ``PATHEXT`` plus the documented per-user install roots, without hardcoding a
  username (``%LOCALAPPDATA%`` / ``%APPDATA%`` are read from the environment).
* spawn uses ``CREATE_NEW_PROCESS_GROUP`` instead of ``start_new_session``;
* ``cancel`` kills the tree with ``taskkill /T /F`` instead of ``os.killpg``;
* the child environment forces UTF-8 (``PYTHONIOENCODING``, ``PYTHONUTF8``,
  ``PYTHONLEGACYWINDOWSSTDIO=0``) so a GBK console cannot crash a Python child and
  mojibake cannot reach the event log.
"""
from __future__ import annotations

import os
import queue
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .process import IS_WINDOWS, popen_kwargs, terminate_tree

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/\-]{0,119}$")
MAX_LINE_LEN = 4000
DISCOVER_TIMEOUT = 8.0

#: Windows script shims are executed through their interpreter, never directly by
#: CreateProcess. ``.exe`` first: it is the only true PE binary.
WINDOWS_EXECUTABLE_SUFFIXES: Tuple[str, ...] = (".exe", ".cmd", ".bat", ".ps1")

#: Per-user install roots for the agent CLIs, expanded at discovery time. A
#: ``{binary}`` placeholder is replaced with the bare binary name.
WINDOWS_INSTALL_ROOTS: Tuple[str, ...] = (
    r"{LOCALAPPDATA}\Programs\{binary}\{binary}.exe",
    r"{LOCALAPPDATA}\Programs\{binary}\bin\{binary}.exe",
    r"{LOCALAPPDATA}\{binary}\bin\{binary}.exe",
    r"{APPDATA}\npm\{binary}.cmd",
    r"{APPDATA}\npm\{binary}.exe",
    r"{APPDATA}\npm\{binary}.ps1",
    r"{USERPROFILE}\AppData\Roaming\npm\{binary}.cmd",
    r"{USERPROFILE}\.local\bin\{binary}.exe",
    r"{USERPROFILE}\.{binary}\bin\{binary}.exe",
    r"{ProgramFiles}\{binary}\{binary}.exe",
    r"{ProgramFiles(x86)}\{binary}\{binary}.exe",
    r"{LOCALAPPDATA}\Microsoft\WinGet\Links\{binary}.exe",
)

#: Install roots that belong to one product only. Applying the OpenCode desktop
#: path to every binary would report `claude --version` as `opencode v2.4.3`, i.e.
#: every agent would look installed and actually run the same CLI.
WINDOWS_BINARY_ROOTS: Dict[str, Tuple[str, ...]] = {
    "opencode": (r"{LOCALAPPDATA}\Programs\ai.opencode.desktop\resources\opencode-cli.exe",),
    "opencode-cli": (r"{LOCALAPPDATA}\Programs\ai.opencode.desktop\resources\opencode-cli.exe",),
}


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def sanitize_line(line: str, limit: int = MAX_LINE_LEN) -> str:
    """Remove ANSI escapes/control bytes and clamp length (no log injection)."""
    cleaned = CONTROL_RE.sub("", strip_ansi(line)).replace("\r", "").rstrip("\n")
    if len(cleaned) > limit:
        cleaned = cleaned[:limit] + "…"
    return cleaned


def child_env(base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Environment for a spawned agent: locale + hard UTF-8 for Python children."""
    env = dict(os.environ if base is None else base)
    env.setdefault("LANG", "en_US.UTF-8")
    env.setdefault("LC_ALL", "en_US.UTF-8")
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("PYTHONUTF8", "1")
    if IS_WINDOWS:
        # A legacy console code page (GBK/CP1252) is what makes a Python child raise
        # UnicodeEncodeError on the first non-ASCII character it prints.
        env["PYTHONLEGACYWINDOWSSTDIO"] = "0"
        env.setdefault("NO_COLOR", "1")
    return env


def windows_candidates(binary: str) -> List[str]:
    """Documented per-user/machine install locations for ``binary`` on Windows."""
    templates = list(WINDOWS_INSTALL_ROOTS) + list(WINDOWS_BINARY_ROOTS.get(binary.lower(), ()))
    out: List[str] = []
    seen = set()
    for template in templates:
        try:
            expanded = template.format(binary=binary, **os.environ)
        except (KeyError, IndexError, ValueError):
            continue
        if "{" in expanded or not expanded.strip():
            continue
        if expanded not in seen:
            seen.add(expanded)
            out.append(expanded)
    return out


def resolve_executable(candidates: Iterable[str], extra_dirs: Optional[Iterable[str]] = None) -> Optional[str]:
    """Resolve the first existing executable among ``candidates``.

    On Windows every candidate is also probed with the suffixes from ``PATHEXT``,
    because ``shutil.which`` alone misses command shims written without a suffix and
    misses the per-user install roots entirely.
    """
    for name in candidates:
        found = shutil.which(name)
        if found:
            return found
    if not IS_WINDOWS:
        return None
    extensions = [ext.lower() for ext in WINDOWS_EXECUTABLE_SUFFIXES]
    pathext = os.environ.get("PATHEXT", "")
    for ext in pathext.split(os.pathsep):
        ext = ext.strip().lower()
        if ext and ext not in extensions:
            extensions.append(ext)
    search_dirs: List[str] = [d for d in (extra_dirs or []) if d]
    for name in candidates:
        for directory in search_dirs:
            for ext in extensions:
                candidate = os.path.join(directory, name if name.lower().endswith(ext) else name + ext)
                if os.path.isfile(candidate):
                    return candidate
        # Absolute candidate: probe the literal path with each suffix.
        if os.path.isabs(name):
            for ext in extensions:
                candidate = name if name.lower().endswith(ext) else name + ext
                if os.path.isfile(candidate):
                    return candidate
    for name in candidates:
        for candidate in windows_candidates(name):
            if os.path.isfile(candidate):
                return candidate
    return None


def is_script_shim(path: str) -> bool:
    return path.lower().endswith((".cmd", ".bat", ".ps1"))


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
        resolved = resolve_executable(self.binary_names)
        if resolved:
            return resolved
        if IS_WINDOWS:
            # Last resort: a PATH entry that holds a `.cmd`/`.ps1` shim without the
            # bare name resolving (e.g. `npm i -g` puts `foo.cmd` next to `foo.ps1`).
            for name in self.binary_names:
                for candidate in windows_candidates(name):
                    if os.path.isfile(candidate):
                        return candidate
        return None

    def read_version(self, binary: str) -> Optional[str]:
        try:
            completed = subprocess.run(
                [binary, *self.version_args],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=DISCOVER_TIMEOUT,
                check=False,
                stdin=subprocess.DEVNULL,
                env=child_env(),
            )
        except (OSError, subprocess.SubprocessError, ValueError):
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
        kwargs = dict(
            cwd=workspace,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=child_env(env),
            bufsize=0,
            close_fds=True,
        )
        # Own process group on both platforms: killpg (POSIX) / taskkill /T (Windows).
        kwargs.update(popen_kwargs())
        return subprocess.Popen(argv, **kwargs)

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
        """Terminate the whole process tree (``os.killpg`` / ``taskkill /T /F``)."""
        terminate_tree(process, grace=grace)
