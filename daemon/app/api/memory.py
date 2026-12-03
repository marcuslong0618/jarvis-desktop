"""JME memory proxy endpoints (contract 2.2)."""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Query, Request

from ..container import DesktopApp
from ..services.jme_proxy import fingerprint

router = APIRouter(tags=["memory"])


def _desktop(request: Request) -> DesktopApp:
    return request.app.state.desktop


@router.get("/memory/status")
def memory_status(request: Request) -> Dict[str, Any]:
    return _desktop(request).jme.status()


@router.get("/memory/items")
def list_items(
    request: Request,
    q: Optional[str] = Query(default=None),
    limit: int = Query(default=50),
    offset: int = Query(default=0),
    memory_type: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    return _desktop(request).jme.list_items(
        q=q, limit=limit, offset=offset, memory_type=memory_type, status=status
    )


@router.get("/memory/items/{memory_id}")
def get_item(request: Request, memory_id: str) -> Dict[str, Any]:
    app = _desktop(request)
    item = app.jme.get_item(memory_id)
    app.audit.append("memory.read", memory_id=memory_id)
    return {"connected": True, "item": item}


@router.post("/memory/items")
def create_item(request: Request, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    app = _desktop(request)
    body = payload or {}
    item = app.jme.create_item(body)
    app.audit.append(
        "memory.create",
        memory_id=str(item.get("id") or ""),
        memory_type=str(item.get("memory_type") or ""),
        content_length=len(str(body.get("content") or "")),
        content_fingerprint=fingerprint(str(body.get("content") or "")),
    )
    return {"connected": True, "item": item}


@router.patch("/memory/items/{memory_id}")
def update_item(request: Request, memory_id: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    app = _desktop(request)
    body = payload or {}
    item = app.jme.update_item(memory_id, body)
    app.audit.append(
        "memory.update",
        memory_id=memory_id,
        fields=sorted(k for k in body if k != "content"),
        content_changed="content" in body,
        content_fingerprint=fingerprint(str(body.get("content") or "")) if "content" in body else None,
    )
    return {"connected": True, "item": item}


@router.delete("/memory/items/{memory_id}")
def delete_item(
    request: Request,
    memory_id: str,
    forget_request_id: Optional[str] = Query(default=None),
    confirmation_token: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    """Delete proxies JME's approved-forget transport (JW-01).

    Without an approved ``forget_request_id`` + ``confirmation_token`` JME answers
    403 ``forget_approval_required``; that refusal is surfaced verbatim.
    """
    app = _desktop(request)
    item = app.jme.delete_item(memory_id, forget_request_id, confirmation_token)
    app.audit.append(
        "memory.delete",
        memory_id=memory_id,
        forget_request_id=str(forget_request_id or ""),
        approved=bool(forget_request_id),
    )
    return {"connected": True, "item": item}


__all__ = ["router"]
