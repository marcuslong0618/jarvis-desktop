"""Provider & model management endpoints (contract 2.4)."""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Query, Request

from ..container import DesktopApp

router = APIRouter(tags=["models"])


def _desktop(request: Request) -> DesktopApp:
    return request.app.state.desktop


@router.get("/models")
def list_models(request: Request) -> Dict[str, Any]:
    return _desktop(request).models.list_all()


@router.get("/models/export-client-config")
def export_client_config(request: Request) -> Dict[str, Any]:
    app = _desktop(request)
    snapshot = app.models.export_client_config()
    app.audit.append("models.export", providers=len(snapshot["providers"]), models=len(snapshot["models"]))
    return snapshot


@router.post("/models/providers")
def create_provider(request: Request, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    app = _desktop(request)
    provider = app.models.create_provider(payload or {})
    app.audit.append(
        "models.provider.create",
        provider_id=provider.get("id"),
        api_type=provider.get("api_type"),
        has_api_key=provider.get("has_api_key"),
    )
    return provider


@router.put("/models/providers/{provider_id}")
def update_provider(request: Request, provider_id: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    app = _desktop(request)
    body = payload or {}
    provider = app.models.update_provider(provider_id, body)
    app.audit.append(
        "models.provider.update",
        provider_id=provider_id,
        fields=sorted(body.keys()),
        key_rotated="api_key" in body,
    )
    return provider


@router.delete("/models/providers/{provider_id}")
def delete_provider(
    request: Request, provider_id: str, cascade: bool = Query(default=False)
) -> Dict[str, Any]:
    app = _desktop(request)
    result = app.models.delete_provider(provider_id, cascade=cascade)
    app.audit.append("models.provider.delete", provider_id=provider_id, cascaded=result["cascaded_models"])
    return result


@router.post("/models/items")
def create_model(request: Request, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    app = _desktop(request)
    model = app.models.create_model(payload or {})
    app.audit.append(
        "models.item.create",
        model_row_id=model.get("id"),
        provider_id=model.get("provider_id"),
        model_id=model.get("model_id"),
    )
    return model


@router.put("/models/items/{model_row_id}")
def update_model(request: Request, model_row_id: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    app = _desktop(request)
    body = payload or {}
    model = app.models.update_model(model_row_id, body)
    app.audit.append("models.item.update", model_row_id=model_row_id, fields=sorted(body.keys()))
    return model


@router.delete("/models/items/{model_row_id}")
def delete_model(request: Request, model_row_id: str) -> Dict[str, Any]:
    app = _desktop(request)
    result = app.models.delete_model(model_row_id)
    app.audit.append("models.item.delete", model_row_id=model_row_id)
    return result


__all__ = ["router", "Optional"]
