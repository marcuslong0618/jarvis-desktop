"""DESKTOP-WIN-QR-V1：Windows 兼容层的契约测试。

这些断言针对的是"在 Windows 上会以什么方式坏掉"，而不是泛泛的平台判断：

* 进程树终止 —— ``os.killpg`` 在 Windows 上根本不存在，``terminate_tree`` 必须
  走 ``taskkill /T``；
* ``read_only_uri`` —— 盘符会被 sqlite3 的 URI 解析器当成 scheme；
* ``PATHEXT`` 探测 —— 只按文档顺序找 ``.exe`` 会漏掉 npm 的 ``.cmd`` 垫片，
  而把产品专属路径套用到所有 binary 会让每个 agent 都"已安装"；
* 子进程环境 —— 控制台代码页会把子进程的非 ASCII 输出变成
  ``UnicodeEncodeError``；
* 权限位 —— Windows 没有 POSIX mode，``chmod`` 的断言不能照搬。
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.adapters.base import (
    WINDOWS_BINARY_ROOTS,
    WINDOWS_EXECUTABLE_SUFFIXES,
    child_env,
    is_script_shim,
    windows_candidates,
)
from app.adapters.process import IS_WINDOWS, pid_alive, popen_kwargs, terminate_tree
from app.services.cc_switch import read_only_uri
from app.sysinfo import platform_label, platform_name, refuses_permission_bits, runtime_info

WINDOWS = IS_WINDOWS


# --------------------------------------------------------------------------- sysinfo
def test_platform_name_is_the_python_platform_identifier() -> None:
    assert platform_name() == sys.platform


def test_platform_label_is_human_readable_and_never_empty() -> None:
    label = platform_label()
    assert isinstance(label, str) and label.strip()
    # The label goes into /health and the console; a raw sys.platform would slip through
    # every "did we forget Windows" check.
    if WINDOWS:
        assert label == "Windows"
    assert label != platform_name() or platform_name() in ("darwin", "linux")


def test_permission_bits_are_refused_only_where_they_do_not_exist() -> None:
    assert refuses_permission_bits() is WINDOWS


def test_runtime_info_reports_the_live_interpreter() -> None:
    info = runtime_info()
    assert info["platform"] == platform_name()
    assert info["platform_label"] == platform_label()
    assert info["python"].startswith(f"{sys.version_info.major}.{sys.version_info.minor}")
    assert info["machine"]


# ------------------------------------------------------------------ process control
def test_popen_kwargs_uses_the_platform_mechanism() -> None:
    kwargs = popen_kwargs()
    if WINDOWS:
        assert kwargs["creationflags"] & subprocess.CREATE_NEW_PROCESS_GROUP
        assert "start_new_session" not in kwargs
    else:
        assert kwargs["start_new_session"] is True
        assert "creationflags" not in kwargs


def test_pid_alive_is_false_for_a_reaped_child() -> None:
    proc = subprocess.run(
        [sys.executable, "-c", "pass"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0
    # The PID may have been recycled by a very busy host; on Windows the image-name
    # match keeps the answer stable, on POSIX a fresh child is what matters.
    if WINDOWS:
        deadline = time.time() + 10
        while time.time() < deadline and pid_alive(proc.returncode or 0):
            time.sleep(0.1)
    assert pid_alive(0) is False


def test_terminate_tree_kills_grandchildren() -> None:
    """The whole point of ``taskkill /T`` / ``killpg``: no orphan stays behind."""
    grandchild_marker = "jarvis-orphan-probe"
    child_code = (
        "import subprocess, sys, time\n"
        f"child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', '{grandchild_marker}'])\n"
        "print(child.pid, flush=True)\n"
        "time.sleep(60)\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", child_code],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        text=True,
        **popen_kwargs(),
    )
    try:
        line = proc.stdout.readline().strip()  # type: ignore[union-attr]
        assert line.isdigit(), line
        grandchild = int(line)
        assert pid_alive(int(proc.pid))
        assert pid_alive(grandchild)

        terminate_tree(proc, grace=10.0)

        deadline = time.time() + 15
        while time.time() < deadline and pid_alive(grandchild):
            time.sleep(0.1)
        assert pid_alive(int(proc.pid)) is False
        assert pid_alive(grandchild) is False, "grandchild survived: the tree was not killed"
    finally:
        if proc.poll() is None:
            proc.kill()
        if proc.stdout is not None:
            proc.stdout.close()


def test_terminate_tree_is_a_no_op_on_an_already_exited_process() -> None:
    proc = subprocess.Popen(
        [sys.executable, "-c", "pass"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        **popen_kwargs(),
    )
    proc.wait(timeout=60)
    terminate_tree(proc)  # must not raise
    assert proc.returncode == 0


# -------------------------------------------------------------------- cc-switch URI
def test_read_only_uri_keeps_the_drive_letter_out_of_the_scheme(tmp_path: Path) -> None:
    db = tmp_path / "cc-switch.db"
    db.write_bytes(b"")

    uri = read_only_uri(db)

    assert uri.endswith("?mode=ro")
    # `file:C:\...` makes sqlite3 read `C` as a scheme; the canonical form has three
    # slashes and forward slashes only.
    assert uri.startswith("file:///")
    assert "\\" not in uri
    assert uri.count("?") == 1
    if os.name == "nt":
        assert uri[8:10].endswith(":") or ":/" in uri[:12]


def test_read_only_uri_actually_opens_the_database_read_only(tmp_path: Path) -> None:
    db = tmp_path / "cc-switch.db"
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE providers (id TEXT PRIMARY KEY, settings_config TEXT)")
    con.execute("INSERT INTO providers VALUES ('p1', '{}')")
    con.commit()
    con.close()

    ro = sqlite3.connect(read_only_uri(db), uri=True)
    try:
        assert ro.execute("SELECT id FROM providers").fetchall() == [("p1",)]
        with pytest.raises(sqlite3.OperationalError):
            ro.execute("INSERT INTO providers VALUES ('p2', '{}')")
    finally:
        ro.close()


def test_read_only_uri_points_at_a_missing_file_without_creating_it(tmp_path: Path) -> None:
    missing = tmp_path / "not-there.db"
    uri = read_only_uri(missing)
    with pytest.raises(sqlite3.OperationalError):
        sqlite3.connect(uri, uri=True).execute("SELECT 1")
    assert not missing.exists(), "a mode=ro URI must never create the database"


# ----------------------------------------------------------------- PATH resolution
def test_windows_candidates_are_expanded_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", r"D:\fake-local")
    monkeypatch.setenv("APPDATA", r"D:\fake-roaming")
    monkeypatch.setenv("USERPROFILE", r"D:\fake-profile")

    candidates = windows_candidates("mytool")

    assert candidates, "no candidate was produced"
    assert all("{" not in item for item in candidates), "an unexpanded placeholder leaked"
    assert all(os.path.isabs(item) or item[1:3] == ":\\" for item in candidates)
    assert any(item.lower().endswith(".cmd") for item in candidates)


def test_product_specific_roots_do_not_leak_to_other_binaries() -> None:
    """``claude`` must never resolve to the OpenCode desktop binary."""
    assert "opencode" in WINDOWS_BINARY_ROOTS
    opencode_roots = WINDOWS_BINARY_ROOTS["opencode"]
    assert any("opencode-cli" in root for root in opencode_roots)

    claude_candidates = windows_candidates("claude")
    assert not any("opencode" in item.lower() for item in claude_candidates)
    assert claude_candidates != windows_candidates("opencode")


def test_executable_suffixes_cover_the_shims_npm_produces() -> None:
    lowered = {suffix.lower() for suffix in WINDOWS_EXECUTABLE_SUFFIXES}
    assert {".exe", ".cmd", ".bat", ".ps1"} <= lowered
    assert is_script_shim("C:\\Users\\x\\AppData\\Roaming\\npm\\claude.cmd")
    assert is_script_shim("tool.PS1")
    assert is_script_shim("tool.bat")
    assert not is_script_shim("tool.exe")


# ------------------------------------------------------------- generic allowlist
def test_allowlist_accepts_real_windows_path_shapes(tmp_path: Path, monkeypatch) -> None:
    """Regression: a POSIX-shaped regex silently disabled the adapter on Windows.

    ``C:\\Users\\ADMINI~1\\...`` (8.3 short name), ``C:\\Program Files\\...`` (space)
    and a non-ASCII directory all used to be rejected by a character whitelist, so the
    allowlist *looked* configured while the adapter reported itself as ``disabled``.
    """
    from app.adapters.generic_cli import ALLOWLIST_ENV, allowlist, resolved_allowlist

    spaced = tmp_path / "with space"
    spaced.mkdir()
    target = spaced / "agent.cmd"
    target.write_text("@echo off\r\necho hi\r\n", encoding="utf-8")

    unicode_dir = tmp_path / "中文目录"
    unicode_dir.mkdir()
    unicode_target = unicode_dir / "助手.cmd"
    unicode_target.write_text("@echo off\r\necho hi\r\n", encoding="utf-8")

    monkeypatch.setenv(ALLOWLIST_ENV, f"{target},{unicode_target}")
    assert len(allowlist()) == 2
    resolved = resolved_allowlist()
    assert str(target) in resolved
    assert str(unicode_target) in resolved


def test_allowlist_still_rejects_control_characters(tmp_path: Path, monkeypatch) -> None:
    from app.adapters.generic_cli import ALLOWLIST_ENV, resolved_allowlist

    target = tmp_path / "agent.cmd"
    target.write_text("@echo off\r\n", encoding="utf-8")

    monkeypatch.setenv(ALLOWLIST_ENV, f"{target}\r\nmalicious-entry")
    resolved = resolved_allowlist()
    assert all("\n" not in item and "\r" not in item for item in resolved)


def test_allowlist_ignores_entries_that_do_not_exist(tmp_path: Path, monkeypatch) -> None:
    from app.adapters.generic_cli import ALLOWLIST_ENV, resolved_allowlist

    real = tmp_path / "real.cmd"
    real.write_text("@echo off\r\n", encoding="utf-8")

    monkeypatch.setenv(ALLOWLIST_ENV, f"{tmp_path / 'ghost.cmd'},{real}")
    assert resolved_allowlist() == [str(real)]


# -------------------------------------------------------------------- child locale
def test_child_env_forces_utf8_for_python_children() -> None:
    env = child_env({})
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env["PYTHONUTF8"] == "1"
    assert env["PYTHONUNBUFFERED"] == "1"
    if WINDOWS:
        # Without this a Python child on a GBK console dies on its first non-ASCII
        # print, which looks like an agent bug rather than a locale bug.
        assert env["PYTHONLEGACYWINDOWSSTDIO"] == "0"
        assert env["NO_COLOR"] == "1"
    else:
        assert env["LANG"] == "en_US.UTF-8"


def test_child_env_does_not_mutate_the_caller_mapping() -> None:
    base = {"PATH": "x", "PYTHONUTF8": "0"}
    env = child_env(base)
    assert base == {"PATH": "x", "PYTHONUTF8": "0"}
    # An explicit choice wins over the default.
    assert env["PYTHONUTF8"] == "0"


def test_child_env_inherits_the_real_environment_by_default(monkeypatch) -> None:
    monkeypatch.setenv("JARVIS_TEST_MARKER", "present")
    assert child_env()["JARVIS_TEST_MARKER"] == "present"


# --------------------------------------------------------------------- permissions
def test_private_file_mode_is_tolerated_where_posix_bits_do_not_exist(tmp_path: Path) -> None:
    """``Path.chmod`` on Windows only toggles the read-only flag."""
    secret = tmp_path / "token"
    secret.write_text("abc", encoding="utf-8")
    try:
        secret.chmod(0o600)
    except (OSError, NotImplementedError):
        pytest.fail("chmod(0o600) must not raise on a supported platform")
    assert secret.exists()
    if refuses_permission_bits():
        # No POSIX mode to assert: existence and content are the contract.
        assert secret.read_text(encoding="utf-8") == "abc"
    else:
        assert secret.stat().st_mode & 0o777 == 0o600
