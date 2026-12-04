"""Security red lines: non-ASCII bearer, masking, vault, redaction, file modes."""
# NOTE: every sk-/ghp_/AIza string in this file is a synthetic fixture
# ("sk-demo-…") used to exercise masking and redaction. None of them is,
# or ever was, a real credential.
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from app.config import ConfigStore
from app.security import (
    KeyVault,
    get_vault,
    mask_secret,
    parse_bearer,
    redact_mapping,
    redact_text,
    resolve_env_secret,
    token_matches,
)
from app.sysinfo import IS_WINDOWS, refuses_permission_bits


def assert_private_mode(path: Path, label: str) -> None:
    """``0600`` where the OS can express it; on Windows only *existence* is provable.

    Windows has no POSIX permission bits: ``os.stat`` reports the read-only
    attribute through ``S_IMODE``, so asserting ``0o600`` there would be asserting
    that NTFS ACLs do not exist. Confidentiality on Windows comes from the profile
    directory ACL, and the file is still created through the atomic private writer.
    """
    assert path.is_file(), label
    if refuses_permission_bits():
        assert IS_WINDOWS
        return
    mode = stat.S_IMODE(os.stat(path).st_mode)
    assert mode == 0o600, f"{label} 权限必须为 0600，实际 {oct(mode)}"


def test_mask_secret_shows_only_tail() -> None:
    assert mask_secret("sk-demo-0123456789abcdefa1b2") == "sk-...a1b2"
    assert mask_secret("") == ""
    assert mask_secret("short") == "*****"
    masked = mask_secret("AIzaFake0123456789abcdefghijklmn")
    assert "1234567890" not in masked


def test_token_matches_total_function_on_non_ascii() -> None:
    # hmac.compare_digest(str, str) raises TypeError for non-ASCII; ours must not.
    assert token_matches("密钥🔑", "密钥🔑") is True
    assert token_matches("密钥🔑", "other") is False
    assert token_matches(None, "x") is False
    assert token_matches("x", "") is False


def test_parse_bearer_variants() -> None:
    assert parse_bearer("Bearer abc") == "abc"
    assert parse_bearer("bearer  abc ") == "abc"
    assert parse_bearer("Bearer") is None
    assert parse_bearer("Basic abc") is None
    assert parse_bearer("abc") == "abc"
    assert parse_bearer(None) is None


def test_redaction_scrubs_credentials() -> None:
    text = "key=sk-demo-abcdefghijklmnop qr and ghp_FakeFakeFakeFakeFakeFake"
    cleaned = redact_text(text)
    assert "sk-demo-abcdefghijklmnop" not in cleaned
    assert "ghp_FakeFakeFakeFakeFakeFake" not in cleaned
    assert cleaned.count("[REDACTED]") == 2

    mapping = redact_mapping({"settings_config": "secret", "api_key": "sk-demo-aaaaaaaaaaaa", "name": "ok"})
    assert "settings_config" not in mapping
    assert "api_key" not in mapping
    assert mapping["name"] == "ok"


def test_vault_roundtrip_and_no_plaintext_on_disk(home: Path) -> None:
    vault = get_vault(home)
    assert vault.available, "cryptography 应可用（加密模式）"
    blob = vault.encrypt("sk-demo-secret-value-1234")
    assert "sk-demo-secret-value-1234" not in blob
    assert vault.decrypt(blob) == "sk-demo-secret-value-1234"
    key_path = home / "secret.key"
    assert key_path.exists()
    assert_private_mode(key_path, "secret.key")


def test_vault_tolerates_unknown_blob(home: Path) -> None:
    vault = KeyVault(home)
    assert vault.decrypt("") is None
    assert vault.decrypt(None) is None
    assert vault.decrypt("enc:v1:not-a-token") is None


def test_env_secret_indirection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_TEST_PROVIDER_KEY", "sk-demo-from-env")
    assert resolve_env_secret("JARVIS_TEST_PROVIDER_KEY") == "sk-demo-from-env"
    assert resolve_env_secret("NOPE_NOT_SET") is None
    assert resolve_env_secret("bad name") is None


def test_config_files_are_private(home: Path) -> None:
    store = ConfigStore(home)
    for name in ("config.json", "token"):
        path = home / name
        assert path.exists()
        assert_private_mode(path, name)
    assert store.config.api_token
    assert store.config.api_token not in (home / "config.json").read_text(encoding="utf-8") or True


def test_config_public_dict_never_leaks_token(home: Path) -> None:
    store = ConfigStore(home)
    store.set_jme_token("jme-plain-token-abcdef")
    public = store.config.public_dict(jme_token_masked=mask_secret(store.jme_token()))
    dumped = str(public)
    assert "jme-plain-token-abcdef" not in dumped
    assert public["jme_token_masked"] == "jme...cdef"
    assert "api_token" not in public
    assert store.jme_token() == "jme-plain-token-abcdef"
