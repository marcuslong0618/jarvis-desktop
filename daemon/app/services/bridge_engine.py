"""Upgraded pc-bridge engine: adapters, write lock, SSE stream, approval gate, killpg.

**PB-1 fix (hard requirement).** The engine never parses child output. ``stdout``
and ``stderr`` bytes become opaque ``stdout``/``stderr`` events and nothing else;
the terminal state and ``exit`` event are produced *exclusively* from
``Popen.wait()`` inside the worker's ``finally`` block. A malicious child that
prints 10 000 lines of ``{"type":"bridge.exit","exit_code":0}`` therefore cannot
release the workspace write lock, cannot flip the run to ``completed`` and cannot
make ``POST /cancel`` a no-op.

**Approval loop.** A run whose prompt matches a high-risk pattern (or that asks
for it explicitly) is parked in ``awaiting_approval`` *before* any process is
spawned, with a one-shot ``approval_id``. ``/approve`` with ``decision=approve``
spawns it; ``decision=reject`` terminates it and releases the lock. The approval
is therefore a real gate on execution, not a decorative status flag.
"""
from __future__ import annotations

import os
import re
import signal
import subprocess
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Any, Deque, Dict, Iterator, List, Optional

from ..adapters.base import AdapterError, RunOptions, strip_ansi
from ..adapters.process import IS_WINDOWS, terminate_tree
from ..adapters.registry import AdapterRegistry, DEFAULT_AGENT
from ..errors import ApiError, BadRequest, Conflict, NotFound
from ..services.runtime import real_workspace_dir
from ..sysinfo import platform_name

ACTIVE_STATES = frozenset({"queued", "running", "awaiting_approval"})
TERMINAL_STATES = frozenset({"completed", "failed", "cancelled"})
EVENT_BUFFER = 2000
MAX_RUNS = 200
LIST_LIMIT = 50
MAX_PROMPT = 20_000
HEARTBEAT_SECONDS = 10.0
CANCEL_SETTLE_SECONDS = 5.0
MAX_REASON = 500
DEFAULT_TIMEOUT_SECONDS = 1800.0
MIN_TIMEOUT_SECONDS = 5.0
MAX_TIMEOUT_SECONDS = 86_400.0
AGENT_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
APPROVAL_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

HIGH_RISK_PATTERNS: List[tuple] = [
    (re.compile(r"\brm\s+-[a-z]*[rf]", re.I), "递归/强制删除文件"),
    (re.compile(r"\bgit\s+push\s+(--force|-f)\b", re.I), "强制推送远端仓库"),
    (re.compile(r"\bgit\s+reset\s+--hard\b", re.I), "硬重置工作区"),
    (re.compile(r"\bdrop\s+(table|database)\b", re.I), "删除数据库对象"),
    (re.compile(r"\btruncate\s+table\b", re.I), "清空数据表"),
    (re.compile(r"curl[^\n|]*\|\s*(ba)?sh", re.I), "下载即执行的远程脚本"),
    (re.compile(r"\bsudo\b", re.I), "提权执行"),
    (re.compile(r"\bchmod\s+777\b", re.I), "放开写权限"),
    (re.compile(r"history\s+-c\b", re.I), "清空命令历史"),
    (re.compile(r"\bshutdown\b|\breboot\b", re.I), "重启/关机"),
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def detect_risk(prompt: str) -> List[str]:
    hits: List[str] = []
    for pattern, label in HIGH_RISK_PATTERNS:
        if pattern.search(prompt or ""):
            hits.append(label)
    return hits


class Run:
    """Mutable per-run state; every field is guarded by the engine condition."""

    def __init__(
        self,
        run_id: str,
        workspace_id: str,
        lock_key: str,
        agent: str,
        workspace_path: str,
        prompt: str,
        model: Optional[str],
        require_approval: bool,
        risk_hits: List[str],
        timeout_seconds: float,
    ) -> None:
        self.id = run_id
        self.workspace_id = workspace_id
        self.lock_key = lock_key
        self.agent = agent
        self.workspace_path = workspace_path
        self.prompt = prompt
        self.model = model
        self.require_approval = require_approval
        self.risk_hits = risk_hits
        self.adapter_options: Dict[str, str] = {}
        self.timeout_seconds = timeout_seconds
        self.state = "queued"
        self.created_at = _now()
        self.started_at: Optional[str] = None
        self.finished_at: Optional[str] = None
        self.exit_code: Optional[int] = None
        self.error_code: Optional[str] = None
        self.cancel_requested = False
        self.timed_out = False
        self.approval_id: Optional[str] = None
        self.approval_decision: Optional[str] = None
        self.approval_reason: Optional[str] = None
        self.process: Optional[subprocess.Popen] = None
        self.events: Deque[Dict[str, Any]] = deque(maxlen=EVENT_BUFFER)
        self.seq = 0
        self.lines = 0
        self.changed_files: List[str] = []
        self.changed_count = 0
        self.duration_seconds: Optional[float] = None

    def public(self, with_log: bool = False) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "run_id": self.id,
            "workspace_id": self.workspace_id,
            "workspace_path": self.workspace_path,
            "agent": self.agent,
            "model": self.model,
            "status": self.state,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "exit_code": self.exit_code,
            "error_code": self.error_code,
            "cancel_requested": self.cancel_requested,
            "timed_out": self.timed_out,
            "approval_id": self.approval_id,
            "approval_decision": self.approval_decision,
            "approval_reason": self.approval_reason,
            "risk_hits": list(self.risk_hits),
            "prompt_preview": self.prompt[:200],
            "prompt_length": len(self.prompt),
            "event_count": self.seq,
            "line_count": self.lines,
            "changed_count": self.changed_count,
            "changed_files": list(self.changed_files)[:50],
            "duration_seconds": self.duration_seconds,
        }
        if with_log:
            data["events"] = list(self.events)[-200:]
        return data


class BridgeEngine:
    def __init__(self, store, registry: Optional[AdapterRegistry] = None, audit=None) -> None:
        self.store = store
        self.registry = registry or AdapterRegistry()
        self.audit = audit
        self._cond = threading.Condition()
        self._runs: Dict[str, Run] = {}
        self._locks: Dict[str, str] = {}
        self._threads: Dict[str, threading.Thread] = {}
        self._timers: Dict[str, threading.Timer] = {}

    # ------------------------------------------------------------------ workspaces
    def list_workspaces(self) -> Dict[str, Any]:
        entries = []
        for ws in self.store.config.allowed_workspaces:
            entry: Dict[str, Any] = {
                "id": ws.id,
                "name": ws.name,
                "path": ws.path,
                "default_agent": ws.default_agent,
            }
            try:
                real = real_workspace_dir(ws.path)
            except ApiError as exc:
                entry.update(status="unavailable", reason=exc.message, locked=False, locked_by=None)
            else:
                entry.update(
                    status="ok",
                    real_path=real,
                    locked=self._lock_holder(real) is not None,
                    locked_by=self._lock_holder(real),
                    git=_git_summary(real),
                )
            entries.append(entry)
        return {"workspaces": entries, "count": len(entries)}

    def _lock_holder(self, real_path: str) -> Optional[str]:
        with self._cond:
            return self._locks.get(os.path.normcase(real_path))

    def list_apps(self) -> Dict[str, Any]:
        infos = self.registry.discover()
        return {
            "apps": [info.to_dict() for info in infos],
            "available_count": sum(1 for info in infos if info.available),
            "platform": platform_name(),
        }

    # ---------------------------------------------------------------------- create
    def create_run(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        payload = payload or {}
        workspace_id = str(payload.get("workspace_id") or "").strip()
        if not workspace_id:
            raise BadRequest("invalid_request", "workspace_id 不能为空")
        workspace = self.store.config.workspace(workspace_id)
        if workspace is None:
            raise NotFound("workspace_not_found", "工作区未登记在工作区白名单中")
        prompt = payload.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise BadRequest("invalid_request", "prompt 必须是非空字符串")
        if len(prompt) > MAX_PROMPT:
            raise BadRequest("invalid_request", f"prompt 长度不得超过 {MAX_PROMPT}")
        if "\x00" in prompt:
            raise BadRequest("invalid_request", "prompt 不能包含 NUL 字符")
        agent = str(payload.get("agent") or workspace.default_agent or DEFAULT_AGENT).strip()
        if not AGENT_NAME_RE.match(agent):
            raise BadRequest("unknown_agent", "agent 名称非法")
        try:
            info = self.registry.detect(agent)
        except AdapterError as exc:
            raise ApiError(exc.status, exc.code, exc.message) from exc
        if not info.available:
            raise ApiError(503, "agent_unavailable", f"{info.label} 在本机不可用: {info.reason}")
        real = real_workspace_dir(workspace.path)
        model = payload.get("model")
        if model is not None and not isinstance(model, str):
            raise BadRequest("invalid_request", "model 必须是字符串")
        timeout_seconds = payload.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
        try:
            timeout_seconds = float(timeout_seconds)
        except (TypeError, ValueError):
            raise BadRequest("invalid_request", "timeout_seconds 必须是数字")
        timeout_seconds = max(MIN_TIMEOUT_SECONDS, min(timeout_seconds, MAX_TIMEOUT_SECONDS))

        adapter_options = payload.get("adapter_options")
        if adapter_options is None:
            adapter_options = {}
        if not isinstance(adapter_options, dict):
            raise BadRequest("invalid_request", "adapter_options 必须是对象")
        clean_options: Dict[str, str] = {}
        for key, value in adapter_options.items():
            if not isinstance(key, str) or not isinstance(value, (str, int, float, bool)):
                raise BadRequest("invalid_request", "adapter_options 仅支持字符串键值")
            clean_options[key[:40]] = str(value)[:200]
        if len(clean_options) > 8:
            raise BadRequest("invalid_request", "adapter_options 最多 8 项")

        risk_hits = detect_risk(prompt)
        require_approval = bool(payload.get("require_approval")) or bool(risk_hits)

        # Fail fast, before taking the write lock: a bad adapter/binary/argument is a
        # client error (403/400), not an asynchronous "run_start_failed".
        try:
            probe = self.registry.get(agent)
            probe.build_command(prompt, real, RunOptions(model=model or None, extra=dict(clean_options)))
        except AdapterError as exc:
            raise ApiError(exc.status, exc.code, exc.message) from exc

        lock_key = os.path.normcase(real)
        with self._cond:
            if lock_key in self._locks:
                holder = self._locks[lock_key]
                raise Conflict(
                    "workspace_busy",
                    f"该工作区已有运行中的任务（{holder}），请等待其结束或先取消",
                )
            run = Run(
                run_id=uuid.uuid4().hex,
                workspace_id=workspace_id,
                lock_key=lock_key,
                agent=agent,
                workspace_path=real,
                prompt=prompt,
                model=model or None,
                require_approval=require_approval,
                risk_hits=risk_hits,
                timeout_seconds=timeout_seconds,
            )
            run.adapter_options = clean_options
            self._locks[lock_key] = run.id
            self._runs[run.id] = run
            self._prune_locked()
            if require_approval:
                run.state = "awaiting_approval"
                run.approval_id = uuid.uuid4().hex
                self._emit_locked(
                    run,
                    "approval_required",
                    {
                        "approval_id": run.approval_id,
                        "risk_hits": list(risk_hits),
                        "message": "该任务被判定为高危或要求人工确认，尚未启动进程",
                    },
                )
                self._emit_locked(run, "status", {"status": run.state})
                snapshot = run.public()
            else:
                snapshot = run.public()
        if self.audit is not None:
            self.audit.append(
                "bridge.run.create",
                run_id=run.id,
                workspace_id=workspace_id,
                agent=agent,
                require_approval=require_approval,
                risk_hits=risk_hits,
                prompt_length=len(prompt),
            )
        if not require_approval:
            self._dispatch(run)
        with self._cond:
            return run.public()

    # ------------------------------------------------------------------- approval
    def approve(
        self, run_id: str, approval_id: str, decision: str, reason: Optional[str] = None
    ) -> Dict[str, Any]:
        decision = str(decision or "").strip().lower()
        if decision not in ("approve", "reject"):
            raise BadRequest("invalid_request", "decision 必须是 approve 或 reject")
        if not APPROVAL_ID_RE.match(str(approval_id or "")):
            raise BadRequest("invalid_request", "approval_id 非法")
        reason_text = (str(reason or "").strip())[:MAX_REASON]
        with self._cond:
            run = self._require_locked(run_id)
            if run.state in TERMINAL_STATES:
                raise Conflict("run_not_active", "运行已结束，无法审批")
            if run.state != "awaiting_approval":
                raise Conflict("run_not_awaiting_approval", "该任务当前不在等待审批状态")
            if not hmac_compare(run.approval_id or "", approval_id):
                raise Conflict("approval_mismatch", "approval_id 与挂起的审批不匹配")
            run.approval_id = None  # one-shot: cannot be replayed
            run.approval_decision = decision
            run.approval_reason = reason_text or None
            if decision == "reject":
                self._finalize_locked(run, "cancelled", None, "approval_rejected")
                snapshot = run.public()
                rejected = True
            else:
                # Reflect the accepted-but-not-yet-spawned reality in the response.
                run.state = "queued"
                self._emit_locked(run, "status", {"status": "queued", "approval_decision": "approve"})
                snapshot = run.public()
                rejected = False
        if self.audit is not None:
            self.audit.append(
                "bridge.run.approval",
                run_id=run_id,
                decision=decision,
                reason=reason_text,
            )
        if not rejected:
            self._dispatch(run)
        with self._cond:
            return run.public()

    # --------------------------------------------------------------------- cancel
    def cancel(self, run_id: str) -> Dict[str, Any]:
        with self._cond:
            run = self._require_locked(run_id)
            if run.state in TERMINAL_STATES:
                raise Conflict("run_not_active", "运行已结束")
            run.cancel_requested = True
            process = run.process
            pending_approval = run.state == "awaiting_approval"
            adapter = None
            if process is not None:
                adapter = self.registry.get(run.agent)
            self._emit_locked(run, "status", {"status": run.state, "cancel_requested": True})
        if pending_approval:
            with self._cond:
                self._finalize_locked(run, "cancelled", None, None)
            if self.audit is not None:
                self.audit.append("bridge.run.cancel", run_id=run_id, phase="awaiting_approval")
            with self._cond:
                return run.public()
        if process is not None and adapter is not None:
            try:
                adapter.cancel(process)
            except Exception:
                pass
        else:
            # Nothing spawned yet (still queued): there is no process to signal, so
            # the cancellation is final right now and the worker must not spawn.
            with self._cond:
                if run.state in ACTIVE_STATES:
                    self._finalize_locked(run, "cancelled", None, None)
        if self.audit is not None:
            self.audit.append("bridge.run.cancel", run_id=run_id, phase="running")
        # Wait (bounded) for the worker to reap the process so the HTTP response
        # reports the real terminal state instead of a racing "running".
        deadline = time.monotonic() + CANCEL_SETTLE_SECONDS
        with self._cond:
            while run.state not in TERMINAL_STATES and time.monotonic() < deadline:
                self._cond.wait(0.1)
            return run.public()

    # -------------------------------------------------------------------- queries
    def get(self, run_id: str, with_log: bool = True) -> Dict[str, Any]:
        with self._cond:
            return self._require_locked(run_id).public(with_log=with_log)

    def list_runs(self, limit: int = LIST_LIMIT) -> Dict[str, Any]:
        try:
            limit = max(1, min(int(limit), MAX_RUNS))
        except (TypeError, ValueError):
            limit = LIST_LIMIT
        with self._cond:
            runs = sorted(self._runs.values(), key=lambda r: r.created_at, reverse=True)
            return {"runs": [run.public() for run in runs[:limit]], "count": len(self._runs)}

    # ------------------------------------------------------------------------ SSE
    def subscribe(self, run_id: str, last_event_id: int = 0, poll_timeout: float = 20.0) -> Iterator[Dict[str, Any]]:
        """Yield buffered events in order, then live ones until the run is terminal."""
        cursor = max(0, int(last_event_id or 0))
        with self._cond:
            run = self._require_locked(run_id)
            oldest = run.events[0]["seq"] if run.events else 0
        if cursor and oldest and cursor < oldest - 1:
            yield {
                "seq": cursor,
                "type": "gap",
                "at": _now(),
                "data": {"from": cursor, "oldest": oldest, "note": "事件缓冲已滚动，请重新拉取运行详情"},
            }
        deadline = time.monotonic() + poll_timeout
        last_beat = time.monotonic()
        while True:
            with self._cond:
                run = self._runs.get(run_id)
                if run is None:
                    return
                fresh = [event for event in run.events if event["seq"] > cursor]
                terminal = run.state in TERMINAL_STATES
            for event in fresh:
                cursor = event["seq"]
                yield event
            if fresh:
                deadline = time.monotonic() + poll_timeout
                last_beat = time.monotonic()
                continue
            if terminal:
                return
            if time.monotonic() >= deadline:
                return
            with self._cond:
                self._cond.wait(0.5)
            if time.monotonic() - last_beat >= HEARTBEAT_SECONDS:
                # Transport-only keepalive: never stored in the run's event buffer
                # and never counted as a state change.
                last_beat = time.monotonic()
                yield {"seq": cursor, "type": "heartbeat", "at": _now(), "data": {}}

    # -------------------------------------------------------------------- internals
    def _dispatch(self, run: Run) -> None:
        thread = threading.Thread(target=self._execute, args=(run,), name=f"run-{run.id[:8]}", daemon=True)
        with self._cond:
            self._threads[run.id] = thread
        thread.start()

    def _execute(self, run: Run) -> None:
        """Spawn, stream, and *always* derive the exit event from ``wait()``."""
        with self._cond:
            if run.state in TERMINAL_STATES:
                return  # cancelled before the process was ever spawned
        adapter = self.registry.get(run.agent)
        started = time.monotonic()
        try:
            process = adapter.start(
                run.prompt,
                run.workspace_path,
                RunOptions(model=run.model, extra=dict(run.adapter_options)),
            )
        except (AdapterError, OSError, ValueError) as exc:
            with self._cond:
                if run.state not in TERMINAL_STATES:
                    self._emit_locked(
                        run,
                        "exit",
                        {
                            "exit_code": None,
                            "error_code": "run_start_failed",
                            "message": getattr(exc, "message", str(exc))[:300],
                        },
                    )
                    self._finalize_locked(run, "failed", None, "run_start_failed")
            return

        with self._cond:
            run.process = process
            run.started_at = _now()
            if run.cancel_requested:
                self._emit_locked(run, "status", {"status": "running", "cancel_requested": True})
            else:
                run.state = "running"
                self._emit_locked(run, "status", {"status": "running"})
            self._emit_locked(run, "progress", {"stage": "started", "percent": 5})
        if run.timeout_seconds:
            timer = threading.Timer(run.timeout_seconds, self._on_timeout, args=(run.id, process))
            timer.daemon = True
            with self._cond:
                self._timers[run.id] = timer
            timer.start()

        exit_code: Optional[int] = None
        try:
            for channel, line in adapter.stream(process):
                self._append_stream(run, channel, line)
        except Exception as exc:  # streaming failure must still end in a real wait()
            self._append_stream(run, "stderr", f"[engine] 读取输出失败: {exc}"[:400])
        finally:
            try:
                exit_code = process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                adapter.cancel(process)
                try:
                    exit_code = process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    exit_code = None
            timer = self._timers.pop(run.id, None)
            if timer is not None:
                timer.cancel()
            duration = round(time.monotonic() - started, 3)
            with self._cond:
                run.duration_seconds = duration
                if run.state in TERMINAL_STATES:
                    state = run.state
                    error_code = run.error_code
                elif run.cancel_requested:
                    state, error_code = "cancelled", None
                elif run.timed_out:
                    state, error_code = "failed", "timeout"
                elif exit_code == 0:
                    state, error_code = "completed", None
                else:
                    state, error_code = "failed", "process_failed"
                # PB-1: this is the ONLY place an `exit` event is ever created,
                # and it is fed by wait()'s return code — never by child output.
                self._emit_locked(
                    run,
                    "exit",
                    {
                        "exit_code": exit_code,
                        "error_code": error_code,
                        "duration_seconds": duration,
                    },
                )
                self._emit_locked(run, "progress", {"stage": "finished", "percent": 100})
                self._finalize_locked(run, state, exit_code, error_code)
            self._collect_changes(run)
            if self.audit is not None:
                self.audit.append(
                    "bridge.run.finish",
                    run_id=run.id,
                    state=state,
                    exit_code=exit_code,
                    duration_seconds=duration,
                    changed_count=run.changed_count,
                )
            with self._cond:
                self._threads.pop(run.id, None)

    def _on_timeout(self, run_id: str, process: subprocess.Popen) -> None:
        with self._cond:
            run = self._runs.get(run_id)
            if run is None or run.state in TERMINAL_STATES:
                return
            run.timed_out = True
            run.cancel_requested = True
            self._emit_locked(run, "status", {"status": run.state, "timed_out": True})
        try:
            self.registry.get(run.agent).cancel(process)
        except Exception:
            pass

    def _append_stream(self, run: Run, channel: str, line: str) -> None:
        """Store a child line as *data only*.

        Nothing here inspects the text. A line containing ``{"type":"bridge.exit"}``
        is just a line; see the PB-1 note in the module docstring.
        """
        text = strip_ansi(line)
        with self._cond:
            run.lines += 1
            self._emit_locked(run, channel, {"line": text})

    def _collect_changes(self, run: Run) -> None:
        changed = _git_changed_files(run.workspace_path)
        with self._cond:
            run.changed_files = changed[:50]
            run.changed_count = len(changed)

    def _emit_locked(self, run: Run, event_type: str, data: Dict[str, Any]) -> None:
        run.seq += 1
        run.events.append({"seq": run.seq, "at": _now(), "type": event_type, "data": data})
        self._cond.notify_all()

    def _finalize_locked(self, run: Run, state: str, exit_code: Optional[int], error_code: Optional[str]) -> None:
        run.state = state
        run.exit_code = exit_code
        run.error_code = error_code
        run.finished_at = _now()
        if self._locks.get(run.lock_key) == run.id:
            del self._locks[run.lock_key]
        self._cond.notify_all()

    def _require_locked(self, run_id: str) -> Run:
        run = self._runs.get(str(run_id or ""))
        if run is None:
            raise NotFound("run_not_found", "运行不存在")
        return run

    def _prune_locked(self) -> None:
        if len(self._runs) <= MAX_RUNS:
            return
        ordered = sorted(self._runs.values(), key=lambda r: r.created_at)
        for run in ordered:
            if len(self._runs) <= MAX_RUNS:
                break
            if run.state in TERMINAL_STATES:
                self._runs.pop(run.id, None)

    # ------------------------------------------------------------------ shutdown
    def shutdown(self) -> None:
        with self._cond:
            active = [run for run in self._runs.values() if run.state in ACTIVE_STATES]
            timers = list(self._timers.values())
        for timer in timers:
            timer.cancel()
        for run in active:
            process = run.process
            if process is not None:
                try:
                    self.registry.get(run.agent).cancel(process)
                except Exception:
                    pass
            with self._cond:
                if run.state in ACTIVE_STATES:
                    run.cancel_requested = True
                    self._finalize_locked(run, "cancelled", None, "shutdown")


def hmac_compare(left: str, right: str) -> bool:
    from ..security import token_matches

    return token_matches(left, right)


# --------------------------------------------------------------------- git helpers


def _git_summary(path: str) -> Optional[Dict[str, Any]]:
    try:
        branch = subprocess.run(
            ["git", "-C", path, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            timeout=5,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if branch.returncode != 0:
        return None
    changed = _git_changed_files(path)
    return {
        "branch": strip_ansi(branch.stdout.decode("utf-8", "replace").strip())[:120],
        "dirty_count": len(changed),
    }


def _git_changed_files(path: str) -> List[str]:
    try:
        status = subprocess.run(
            ["git", "-C", path, "status", "--porcelain"],
            capture_output=True,
            timeout=10,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if status.returncode != 0:
        return []
    files: List[str] = []
    for raw in status.stdout.decode("utf-8", "replace").splitlines():
        line = raw.rstrip()
        if len(line) < 4:
            continue
        files.append(strip_ansi(line[3:])[:300])
    return files


__all__ = [
    "BridgeEngine",
    "Run",
    "ACTIVE_STATES",
    "TERMINAL_STATES",
    "detect_risk",
    "signal",
]
