"""Provider & model registry persisted at ``~/.jarvis-desktop/models.json``.

Design rules:

* API keys are either **Fernet-encrypted** in the registry or referenced by
  environment variable name (``api_key_env``). No plaintext key is ever written,
  returned, logged, or exported.
* Every read model exposes only ``has_api_key`` + ``api_key_masked``.
* Validation is strict and total: bad input yields ``400``, never a traceback.
"""
from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config import ConfigStore, atomic_write_private
from ..errors import BadRequest, Conflict, NotFound
from ..security import get_vault, mask_secret, resolve_env_secret

PROVIDER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
MODEL_ROW_ID_RE = PROVIDER_ID_RE
SCHEMA_VERSION = 1
API_TYPES = ("openai", "anthropic", "azure-openai", "ollama", "custom")
REASONING_EFFORTS = ("minimal", "low", "medium", "high", "xhigh")
URL_RE = re.compile(r"^https?://[^\s]{1,400}$")
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
MAX_MODELS_PER_PROVIDER = 500

DEFAULT_CATALOG: Dict[str, List[Dict[str, Any]]] = {
    "providers": [
        {
            "id": "anthropic",
            "name": "Anthropic",
            "api_type": "anthropic",
            "base_url": "https://api.anthropic.com",
            "enabled": True,
            "cost_multiplier": 1.0,
        },
        {
            "id": "openai",
            "name": "OpenAI",
            "api_type": "openai",
            "base_url": "https://api.openai.com/v1",
            "enabled": True,
            "cost_multiplier": 1.0,
        },
        {
            "id": "deepseek",
            "name": "DeepSeek",
            "api_type": "openai",
            "base_url": "https://api.deepseek.com/v1",
            "enabled": True,
            "cost_multiplier": 1.0,
        },
        {
            "id": "local-ollama",
            "name": "Ollama (local)",
            "api_type": "ollama",
            "base_url": "http://127.0.0.1:11434/v1",
            "enabled": False,
            "cost_multiplier": 0.0,
        },
    ],
    "models": [],
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _slugify(text: str, fallback: str = "item") -> str:
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", str(text or "")).strip("-").lower()
    return slug[:64] or fallback


def _as_bool(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    return default


def _as_float(value: Any, field: str, *, minimum: float = 0.0, maximum: float = 1e9) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        raise BadRequest("invalid_request", f"{field} 必须是数字")
    if parsed != parsed or parsed in (float("inf"), float("-inf")):
        raise BadRequest("invalid_request", f"{field} 必须是有限数字")
    if parsed < minimum or parsed > maximum:
        raise BadRequest("invalid_request", f"{field} 必须在 {minimum}..{maximum} 之间")
    return parsed


def _as_int(value: Any, field: str, *, minimum: int = 0, maximum: int = 100_000_000) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise BadRequest("invalid_request", f"{field} 必须是整数")
    if parsed < minimum or parsed > maximum:
        raise BadRequest("invalid_request", f"{field} 必须在 {minimum}..{maximum} 之间")
    return parsed


def _as_text(value: Any, field: str, *, max_len: int = 200, required: bool = False) -> str:
    text = "" if value is None else str(value).strip()
    if required and not text:
        raise BadRequest("invalid_request", f"{field} 不能为空")
    if len(text) > max_len:
        raise BadRequest("invalid_request", f"{field} 长度不得超过 {max_len}")
    return text


class ModelRegistry:
    """Thread-safe CRUD over providers and models."""

    def __init__(self, store: ConfigStore, vault_home: Optional[Path] = None) -> None:
        self.store = store
        self.home = Path(vault_home) if vault_home else store.home
        self.path = self.home / "models.json"
        self._lock = threading.RLock()
        self._vault = get_vault(self.home)
        self._data: Dict[str, Any] = {"schema_version": SCHEMA_VERSION, "providers": [], "models": []}
        self._load()

    # ------------------------------------------------------------------ storage
    def _load(self) -> None:
        with self._lock:
            if self.path.exists():
                try:
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    raw = {}
                if isinstance(raw, dict):
                    self._data = {
                        "schema_version": int(raw.get("schema_version") or SCHEMA_VERSION),
                        "providers": [p for p in raw.get("providers") or [] if isinstance(p, dict)],
                        "models": [m for m in raw.get("models") or [] if isinstance(m, dict)],
                    }
                    return
            # First run: seed a key-less starter catalog (no secrets involved).
            self._data = {
                "schema_version": SCHEMA_VERSION,
                "providers": [self._new_provider(p) for p in DEFAULT_CATALOG["providers"]],
                "models": [],
            }
            self._persist()

    def _persist(self) -> None:
        payload = {
            "schema_version": SCHEMA_VERSION,
            "updated_at": _now(),
            "providers": self._data["providers"],
            "models": self._data["models"],
        }
        atomic_write_private(self.path, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")

    # ------------------------------------------------------------------ helpers
    def _new_provider(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        name = _as_text(payload.get("name"), "name", max_len=120, required=True)
        pid = _as_text(payload.get("id"), "id", max_len=64) or _slugify(name, "provider")
        if not PROVIDER_ID_RE.match(pid):
            raise BadRequest("invalid_request", "provider id 仅允许字母、数字、- 与 _，且以字母或数字开头")
        api_type = _as_text(payload.get("api_type"), "api_type", max_len=32) or "openai"
        if api_type not in API_TYPES:
            raise BadRequest("invalid_request", f"api_type 必须是 {list(API_TYPES)} 之一")
        base_url = _as_text(payload.get("base_url"), "base_url", max_len=400, required=True)
        if not URL_RE.match(base_url):
            raise BadRequest("invalid_request", "base_url 必须是以 http(s):// 开头的 URL")
        api_key_enc = ""
        api_key_env = ""
        raw_key = payload.get("api_key")
        if raw_key not in (None, ""):
            if not isinstance(raw_key, str) or len(raw_key) > 512:
                raise BadRequest("invalid_request", "api_key 非法")
            api_key_enc = self._vault.encrypt(raw_key.strip())
        env_name = _as_text(payload.get("api_key_env"), "api_key_env", max_len=128)
        if env_name:
            if not ENV_NAME_RE.match(env_name):
                raise BadRequest("invalid_request", "api_key_env 必须是合法的环境变量名")
            api_key_env = env_name
        now = _now()
        return {
            "id": pid,
            "name": name,
            "api_type": api_type,
            "base_url": base_url,
            "api_key_enc": api_key_enc,
            "api_key_env": api_key_env,
            "enabled": _as_bool(payload.get("enabled"), True),
            "cost_multiplier": _as_float(payload.get("cost_multiplier", 1.0), "cost_multiplier", maximum=100.0),
            "created_at": now,
            "updated_at": now,
        }

    def _public_provider(self, provider: Dict[str, Any], models: List[Dict[str, Any]]) -> Dict[str, Any]:
        env_name = provider.get("api_key_env") or ""
        plain = self._vault.decrypt(provider.get("api_key_enc")) or ""
        has_key = bool(plain) or bool(resolve_env_secret(env_name))
        masked = mask_secret(plain) if plain else (mask_secret(resolve_env_secret(env_name) or "") if env_name else "")
        return {
            "id": provider.get("id"),
            "name": provider.get("name"),
            "api_type": provider.get("api_type"),
            "base_url": provider.get("base_url"),
            "api_key_env": env_name,
            "has_api_key": has_key,
            "api_key_masked": masked,
            "enabled": bool(provider.get("enabled", True)),
            "cost_multiplier": float(provider.get("cost_multiplier") or 1.0),
            "created_at": provider.get("created_at"),
            "updated_at": provider.get("updated_at"),
            "models": [self._public_model(m) for m in models],
        }

    @staticmethod
    def _public_model(model: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": model.get("id"),
            "provider_id": model.get("provider_id"),
            "model_id": model.get("model_id"),
            "display_name": model.get("display_name"),
            "input_cost_per_million": float(model.get("input_cost_per_million") or 0.0),
            "output_cost_per_million": float(model.get("output_cost_per_million") or 0.0),
            "cache_read_cost_per_million": float(model.get("cache_read_cost_per_million") or 0.0),
            "context_window": int(model.get("context_window") or 0),
            "reasoning_efforts": list(model.get("reasoning_efforts") or []),
            "enabled": bool(model.get("enabled", True)),
            "tags": list(model.get("tags") or []),
            "created_at": model.get("created_at"),
            "updated_at": model.get("updated_at"),
        }

    def _find_provider(self, provider_id: str) -> Dict[str, Any]:
        for provider in self._data["providers"]:
            if provider.get("id") == provider_id:
                return provider
        raise NotFound("provider_not_found", "Provider 不存在")

    def _find_model(self, model_row_id: str) -> Dict[str, Any]:
        for model in self._data["models"]:
            if model.get("id") == model_row_id:
                return model
        raise NotFound("model_not_found", "模型不存在")

    # ---------------------------------------------------------------- providers
    def list_all(self) -> Dict[str, Any]:
        with self._lock:
            models_by_provider: Dict[str, List[Dict[str, Any]]] = {}
            for model in self._data["models"]:
                models_by_provider.setdefault(str(model.get("provider_id")), []).append(model)
            providers = [
                self._public_provider(p, models_by_provider.get(str(p.get("id")), []))
                for p in self._data["providers"]
            ]
            return {
                "schema_version": SCHEMA_VERSION,
                "provider_count": len(providers),
                "model_count": len(self._data["models"]),
                "providers": providers,
            }

    def create_provider(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            provider = self._new_provider(payload or {})
            if any(p.get("id") == provider["id"] for p in self._data["providers"]):
                raise Conflict("provider_exists", "Provider id 已存在")
            self._data["providers"].append(provider)
            self._persist()
            return self._public_provider(provider, [])

    def update_provider(self, provider_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            provider = self._find_provider(provider_id)
            payload = payload or {}
            if "name" in payload:
                provider["name"] = _as_text(payload.get("name"), "name", max_len=120, required=True)
            if "api_type" in payload:
                api_type = _as_text(payload.get("api_type"), "api_type", max_len=32)
                if api_type not in API_TYPES:
                    raise BadRequest("invalid_request", f"api_type 必须是 {list(API_TYPES)} 之一")
                provider["api_type"] = api_type
            if "base_url" in payload:
                base_url = _as_text(payload.get("base_url"), "base_url", max_len=400, required=True)
                if not URL_RE.match(base_url):
                    raise BadRequest("invalid_request", "base_url 必须是以 http(s):// 开头的 URL")
                provider["base_url"] = base_url
            if "cost_multiplier" in payload:
                provider["cost_multiplier"] = _as_float(
                    payload.get("cost_multiplier"), "cost_multiplier", maximum=100.0
                )
            if "enabled" in payload:
                provider["enabled"] = _as_bool(payload.get("enabled"), True)
            if "api_key_env" in payload:
                env_name = _as_text(payload.get("api_key_env"), "api_key_env", max_len=128)
                if env_name and not ENV_NAME_RE.match(env_name):
                    raise BadRequest("invalid_request", "api_key_env 必须是合法的环境变量名")
                provider["api_key_env"] = env_name
            if "api_key" in payload:
                raw_key = payload.get("api_key")
                if raw_key in (None, ""):
                    provider["api_key_enc"] = ""
                elif not isinstance(raw_key, str) or len(raw_key) > 512:
                    raise BadRequest("invalid_request", "api_key 非法")
                else:
                    provider["api_key_enc"] = self._vault.encrypt(raw_key.strip())
            provider["updated_at"] = _now()
            self._persist()
            models = [m for m in self._data["models"] if m.get("provider_id") == provider_id]
            return self._public_provider(provider, models)

    def delete_provider(self, provider_id: str, cascade: bool = False) -> Dict[str, Any]:
        with self._lock:
            provider = self._find_provider(provider_id)
            owned = [m for m in self._data["models"] if m.get("provider_id") == provider_id]
            if owned and not cascade:
                raise Conflict(
                    "provider_in_use",
                    f"Provider 下仍有 {len(owned)} 个模型，需 cascade=true 才能删除",
                )
            self._data["models"] = [m for m in self._data["models"] if m.get("provider_id") != provider_id]
            self._data["providers"] = [p for p in self._data["providers"] if p.get("id") != provider_id]
            self._persist()
            return {"deleted": True, "id": provider["id"], "cascaded_models": len(owned)}

    # ------------------------------------------------------------------- models
    def _new_model(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        provider_id = _as_text(payload.get("provider_id"), "provider_id", max_len=64, required=True)
        self._find_provider(provider_id)
        model_id = _as_text(payload.get("model_id"), "model_id", max_len=200, required=True)
        row_id = _as_text(payload.get("id"), "id", max_len=64) or _slugify(f"{provider_id}-{model_id}", "model")
        if not MODEL_ROW_ID_RE.match(row_id):
            raise BadRequest("invalid_request", "model id 仅允许字母、数字、- 与 _")
        efforts = payload.get("reasoning_efforts") or []
        if not isinstance(efforts, list):
            raise BadRequest("invalid_request", "reasoning_efforts 必须是数组")
        clean_efforts: List[str] = []
        for effort in efforts:
            text = str(effort).strip().lower()
            if text not in REASONING_EFFORTS:
                raise BadRequest("invalid_request", f"reasoning_efforts 仅支持 {list(REASONING_EFFORTS)}")
            if text not in clean_efforts:
                clean_efforts.append(text)
        tags = payload.get("tags") or []
        if not isinstance(tags, list):
            raise BadRequest("invalid_request", "tags 必须是数组")
        clean_tags = [str(t).strip()[:40] for t in tags if str(t).strip()][:20]
        now = _now()
        return {
            "id": row_id,
            "provider_id": provider_id,
            "model_id": model_id,
            "display_name": _as_text(payload.get("display_name"), "display_name", max_len=160) or model_id,
            "input_cost_per_million": _as_float(payload.get("input_cost_per_million", 0.0), "input_cost_per_million"),
            "output_cost_per_million": _as_float(payload.get("output_cost_per_million", 0.0), "output_cost_per_million"),
            "cache_read_cost_per_million": _as_float(
                payload.get("cache_read_cost_per_million", 0.0), "cache_read_cost_per_million"
            ),
            "context_window": _as_int(payload.get("context_window", 0), "context_window"),
            "reasoning_efforts": clean_efforts,
            "enabled": _as_bool(payload.get("enabled"), True),
            "tags": clean_tags,
            "created_at": now,
            "updated_at": now,
        }

    def create_model(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            model = self._new_model(payload or {})
            provider_models = [m for m in self._data["models"] if m.get("provider_id") == model["provider_id"]]
            if len(provider_models) >= MAX_MODELS_PER_PROVIDER:
                raise Conflict("too_many_models", f"单个 Provider 最多 {MAX_MODELS_PER_PROVIDER} 个模型")
            if any(m.get("id") == model["id"] for m in self._data["models"]):
                raise Conflict("model_exists", "模型 id 已存在")
            self._data["models"].append(model)
            self._persist()
            return self._public_model(model)

    def update_model(self, model_row_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            model = self._find_model(model_row_id)
            payload = payload or {}
            if "provider_id" in payload:
                provider_id = _as_text(payload.get("provider_id"), "provider_id", max_len=64, required=True)
                self._find_provider(provider_id)
                model["provider_id"] = provider_id
            if "model_id" in payload:
                model["model_id"] = _as_text(payload.get("model_id"), "model_id", max_len=200, required=True)
            for field in ("display_name",):
                if field in payload:
                    model[field] = _as_text(payload.get(field), field, max_len=160) or model.get("model_id")
            for field in ("input_cost_per_million", "output_cost_per_million", "cache_read_cost_per_million"):
                if field in payload:
                    model[field] = _as_float(payload.get(field), field)
            if "context_window" in payload:
                model["context_window"] = _as_int(payload.get("context_window"), "context_window")
            if "reasoning_efforts" in payload:
                efforts = payload.get("reasoning_efforts") or []
                if not isinstance(efforts, list):
                    raise BadRequest("invalid_request", "reasoning_efforts 必须是数组")
                clean: List[str] = []
                for effort in efforts:
                    text = str(effort).strip().lower()
                    if text not in REASONING_EFFORTS:
                        raise BadRequest("invalid_request", f"reasoning_efforts 仅支持 {list(REASONING_EFFORTS)}")
                    if text not in clean:
                        clean.append(text)
                model["reasoning_efforts"] = clean
            if "tags" in payload:
                tags = payload.get("tags") or []
                if not isinstance(tags, list):
                    raise BadRequest("invalid_request", "tags 必须是数组")
                model["tags"] = [str(t).strip()[:40] for t in tags if str(t).strip()][:20]
            if "enabled" in payload:
                model["enabled"] = _as_bool(payload.get("enabled"), True)
            model["updated_at"] = _now()
            self._persist()
            return self._public_model(model)

    def delete_model(self, model_row_id: str) -> Dict[str, Any]:
        with self._lock:
            model = self._find_model(model_row_id)
            self._data["models"] = [m for m in self._data["models"] if m.get("id") != model_row_id]
            self._persist()
            return {"deleted": True, "id": model["id"]}

    # -------------------------------------------------------------------- export
    def export_client_config(self) -> Dict[str, Any]:
        """Key-free catalog snapshot for mobile / Linux hub sync."""
        with self._lock:
            providers = []
            for provider in self._data["providers"]:
                providers.append(
                    {
                        "id": provider.get("id"),
                        "name": provider.get("name"),
                        "api_type": provider.get("api_type"),
                        "base_url": provider.get("base_url"),
                        "enabled": bool(provider.get("enabled", True)),
                        "cost_multiplier": float(provider.get("cost_multiplier") or 1.0),
                        "has_api_key": bool(
                            self._vault.decrypt(provider.get("api_key_enc"))
                            or resolve_env_secret(provider.get("api_key_env"))
                        ),
                    }
                )
            models = [self._public_model(m) for m in self._data["models"]]
        return {
            "schema": "jarvis.models.client.v1",
            "generated_at": _now(),
            "device_id": self.store.config.node_id,
            "secret_policy": "no_plaintext_keys",
            "providers": providers,
            "models": models,
        }

    # ------------------------------------------------------------------- resolve
    def resolve_api_key(self, provider_id: str) -> Optional[str]:
        """Decrypt (or read from env) a provider key for internal use only."""
        with self._lock:
            provider = self._find_provider(provider_id)
            env_key = resolve_env_secret(provider.get("api_key_env"))
            if env_key:
                return env_key
            return self._vault.decrypt(provider.get("api_key_enc"))

    def audit_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "providers": len(self._data["providers"]),
                "models": len(self._data["models"]),
            }
