"""Provider/model registry: masked keys, encrypted storage, key-free export."""
# NOTE: every sk-/ghp_/AIza string in this file is a synthetic fixture
# ("sk-demo-…") used to exercise masking and redaction. None of them is,
# or ever was, a real credential.
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.errors import BadRequest, Conflict, NotFound
from app.adapters.base import RunOptions
from app.services.model_registry import ModelRegistry

PLAINTEXT_KEY = "sk-demo-0123456789abcdefXYZ"


@pytest.fixture()
def registry(store) -> ModelRegistry:
    return ModelRegistry(store)


def test_starter_catalog_has_no_secrets(registry: ModelRegistry) -> None:
    payload = registry.list_all()
    assert payload["provider_count"] >= 1
    dumped = json.dumps(payload, ensure_ascii=False)
    assert "sk-" not in dumped
    assert "settings_config" not in dumped
    assert all(provider["has_api_key"] is False for provider in payload["providers"])


def test_create_provider_masks_and_encrypts(registry: ModelRegistry, store) -> None:
    provider = registry.create_provider(
        {
            "id": "acme",
            "name": "Acme AI",
            "api_type": "openai",
            "base_url": "https://api.acme.test/v1",
            "api_key": PLAINTEXT_KEY,
        }
    )
    assert provider["has_api_key"] is True
    assert provider["api_key_masked"] == "sk-...fXYZ"
    assert PLAINTEXT_KEY not in json.dumps(provider)

    on_disk = (store.home / "models.json").read_text(encoding="utf-8")
    assert PLAINTEXT_KEY not in on_disk, "API Key 必须以密文落盘"
    assert "enc:v1:" in on_disk
    assert registry.resolve_api_key("acme") == PLAINTEXT_KEY


def test_api_key_env_indirection(registry: ModelRegistry, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ACME_KEY_FOR_TEST", "sk-demo-env-value-9999")
    provider = registry.create_provider(
        {
            "id": "env-provider",
            "name": "Env Provider",
            "api_type": "openai",
            "base_url": "https://env.test/v1",
            "api_key_env": "ACME_KEY_FOR_TEST",
        }
    )
    assert provider["has_api_key"] is True
    assert provider["api_key_masked"] == "sk-...9999"
    assert provider["api_key_env"] == "ACME_KEY_FOR_TEST"
    assert registry.resolve_api_key("env-provider") == "sk-demo-env-value-9999"


def test_provider_validation(registry: ModelRegistry) -> None:
    with pytest.raises(BadRequest):
        registry.create_provider({"name": "No URL"})
    with pytest.raises(BadRequest):
        registry.create_provider({"name": "Bad URL", "base_url": "ftp://x"})
    with pytest.raises(BadRequest):
        registry.create_provider({"name": "Bad Type", "base_url": "https://x", "api_type": "weird"})
    with pytest.raises(BadRequest):
        registry.create_provider(
            {"id": "ok", "name": "Env", "base_url": "https://x", "api_key_env": "not a name"}
        )


def test_provider_update_and_delete_guard(registry: ModelRegistry) -> None:
    registry.create_provider(
        {"id": "guard", "name": "Guard", "api_type": "openai", "base_url": "https://guard.test/v1"}
    )
    model = registry.create_model(
        {"provider_id": "guard", "model_id": "guard-large", "input_cost_per_million": 1.5}
    )
    assert model["display_name"] == "guard-large"

    with pytest.raises(Conflict):
        registry.delete_provider("guard")

    result = registry.delete_provider("guard", cascade=True)
    assert result["cascaded_models"] == 1
    assert registry.list_all()["model_count"] == 0
    with pytest.raises(NotFound):
        registry.delete_provider("guard")


def test_model_crud_and_validation(registry: ModelRegistry) -> None:
    registry.create_provider(
        {"id": "mprov", "name": "M Prov", "api_type": "anthropic", "base_url": "https://m.test"}
    )
    model = registry.create_model(
        {
            "provider_id": "mprov",
            "model_id": "claude-test-1",
            "display_name": "Claude Test",
            "input_cost_per_million": 3.0,
            "output_cost_per_million": 15.0,
            "cache_read_cost_per_million": 0.3,
            "context_window": 200000,
            "reasoning_efforts": ["low", "high"],
            "tags": ["fast", "cheap"],
        }
    )
    assert model["context_window"] == 200000
    assert model["reasoning_efforts"] == ["low", "high"]

    updated = registry.update_model(model["id"], {"enabled": False, "input_cost_per_million": 2.5})
    assert updated["enabled"] is False
    assert updated["input_cost_per_million"] == 2.5

    with pytest.raises(BadRequest):
        registry.create_model({"provider_id": "mprov", "model_id": "x", "reasoning_efforts": ["ultra"]})
    with pytest.raises(BadRequest):
        registry.create_model(
            {"provider_id": "mprov", "model_id": "y", "input_cost_per_million": -1}
        )
    with pytest.raises(NotFound):
        registry.create_model({"provider_id": "ghost", "model_id": "z"})

    assert registry.delete_model(model["id"])["deleted"] is True
    assert registry.list_all()["model_count"] == 0


def test_export_client_config_has_no_keys(registry: ModelRegistry) -> None:
    registry.create_provider(
        {
            "id": "exported",
            "name": "Exported",
            "api_type": "openai",
            "base_url": "https://export.test/v1",
            "api_key": PLAINTEXT_KEY,
        }
    )
    registry.create_model({"provider_id": "exported", "model_id": "exp-model"})
    snapshot = registry.export_client_config()
    dumped = json.dumps(snapshot, ensure_ascii=False)
    assert PLAINTEXT_KEY not in dumped
    assert "api_key_enc" not in dumped
    assert "api_key_masked" not in dumped
    assert snapshot["secret_policy"] == "no_plaintext_keys"
    assert snapshot["schema"] == "jarvis.models.client.v1"
    assert snapshot["providers"][-1]["has_api_key"] is True
    assert snapshot["models"][-1]["model_id"] == "exp-model"


def test_persistence_across_instances(store) -> None:
    first = ModelRegistry(store)
    first.create_provider(
        {"id": "persist", "name": "Persist", "api_type": "openai", "base_url": "https://p.test", "api_key": PLAINTEXT_KEY}
    )
    second = ModelRegistry(store)
    providers = {p["id"]: p for p in second.list_all()["providers"]}
    assert providers["persist"]["has_api_key"] is True
    assert second.resolve_api_key("persist") == PLAINTEXT_KEY


def test_generic_cli_allowlist_accepts_absolute_paths(tmp_path, agent_cli) -> None:
    """Regression: a leading '/' (and a Windows 'C:\\') in the allowlist used to fail."""
    import os
    import sys

    from app.adapters.generic_cli import GenericCliAdapter, _resolve_entry
    from app.adapters.process import IS_WINDOWS

    script = agent_cli(tmp_path / "agent")
    assert _resolve_entry(str(script)) == str(script)
    assert _resolve_entry("../bin/sh") is None
    if IS_WINDOWS:
        # Windows has no /bin/echo; the absolute-path acceptance is proven with the
        # interpreter that is guaranteed to exist on this machine.
        assert _resolve_entry(sys.executable) == sys.executable
    else:
        assert _resolve_entry("/bin/echo") == "/bin/echo"

    os.environ["JARVIS_DESKTOP_GENERIC_ALLOWLIST"] = str(script)
    try:
        adapter = GenericCliAdapter()
        info = adapter.discover()
        assert info.available is True
        assert info.status == "ready"
        assert adapter.build_command("prompt", str(tmp_path), RunOptions()) == [str(script), "prompt"]
    finally:
        os.environ.pop("JARVIS_DESKTOP_GENERIC_ALLOWLIST", None)


def test_generic_cli_disabled_without_allowlist() -> None:
    import os

    from app.adapters.generic_cli import GenericCliAdapter

    os.environ.pop("JARVIS_DESKTOP_GENERIC_ALLOWLIST", None)
    info = GenericCliAdapter().discover()
    assert info.available is False
    assert info.status == "disabled"


def test_generic_cli_selects_allowlisted_binary(tmp_path, agent_cli) -> None:
    """Multi-entry allowlist: adapter_options.binary picks one; others are refused."""
    import os
    import sys

    from app.adapters.base import AdapterError, RunOptions
    from app.adapters.generic_cli import GenericCliAdapter
    from app.adapters.process import IS_WINDOWS

    first = agent_cli(tmp_path / "first-agent")
    second = agent_cli(tmp_path / "second-agent")

    os.environ["JARVIS_DESKTOP_GENERIC_ALLOWLIST"] = f"{first},{second}"
    try:
        adapter = GenericCliAdapter()
        assert adapter.build_command("p", str(tmp_path), RunOptions()) == [str(first), "p"]
        assert adapter.build_command("p", str(tmp_path), RunOptions(extra={"binary": str(second)})) == [
            str(second),
            "p",
        ]
        # A real binary that is *not* allowlisted must be refused on every platform.
        outsider = sys.executable if IS_WINDOWS else "/bin/rm"
        with pytest.raises(AdapterError) as excinfo:
            adapter.build_command("p", str(tmp_path), RunOptions(extra={"binary": outsider}))
        assert excinfo.value.status == 403
        assert excinfo.value.code == "binary_not_allowed"
    finally:
        os.environ.pop("JARVIS_DESKTOP_GENERIC_ALLOWLIST", None)


def test_generic_cli_start_keeps_selected_binary(monkeypatch, tmp_path, agent_cli) -> None:
    """BaseAdapter.start must not rewrite an absolute argv[0] back to the first entry."""
    import os
    import subprocess

    from app.adapters import process as process_mod
    from app.adapters.base import RunOptions
    from app.adapters.generic_cli import GenericCliAdapter

    first = agent_cli(tmp_path / "first-agent")
    second = agent_cli(tmp_path / "second-agent")
    os.environ["JARVIS_DESKTOP_GENERIC_ALLOWLIST"] = f"{first},{second}"
    captured = {}

    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs

        class Dummy:
            pid = 1

        return Dummy()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    try:
        adapter = GenericCliAdapter()
        adapter.start("30", str(tmp_path), RunOptions(extra={"binary": str(second)}))
        assert captured["argv"][0] == str(second), captured["argv"]
        assert captured["argv"][1] == "30"
        # Own process group on both platforms, never a shell.
        if process_mod.IS_WINDOWS:
            assert captured["kwargs"]["creationflags"] == getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200
            )
            assert "start_new_session" not in captured["kwargs"]
        else:
            assert captured["kwargs"]["start_new_session"] is True
        assert captured["kwargs"].get("shell") is None
        # UTF-8 is forced for children so a GBK console cannot break them.
        assert captured["kwargs"]["env"]["PYTHONIOENCODING"] == "utf-8"
    finally:
        os.environ.pop("JARVIS_DESKTOP_GENERIC_ALLOWLIST", None)
