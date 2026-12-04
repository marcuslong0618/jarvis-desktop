"""pc-bridge style bridge endpoints (contract 2.5) including the SSE event stream."""
from __future__ import annotations

import json
from typing import Any, AsyncIterator, Dict, Optional

from fastapi import APIRouter, Header, Query, Request
from starlette.responses import StreamingResponse

from ..container import DesktopApp
from ..errors import BadRequest
from ..sysinfo import platform_label, platform_name

router = APIRouter(tags=["bridge"])

SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def _desktop(request: Request) -> DesktopApp:
    return request.app.state.desktop


@router.get("/bridge/apps")
def list_apps(request: Request, refresh: bool = Query(default=False)) -> Dict[str, Any]:
    app = _desktop(request)
    infos = app.registry.discover(refresh=refresh)
    return {
        "apps": [info.to_dict() for info in infos],
        "available_count": sum(1 for info in infos if info.available),
        "platform": platform_name(),
        "platform_label": platform_label(),
    }


@router.get("/bridge/workspaces")
def list_workspaces(request: Request) -> Dict[str, Any]:
    return _desktop(request).engine.list_workspaces()


@router.post("/bridge/runs", status_code=202)
def create_run(request: Request, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return _desktop(request).engine.create_run(payload or {})


@router.get("/bridge/runs")
def list_runs(request: Request, limit: int = Query(default=50)) -> Dict[str, Any]:
    return _desktop(request).engine.list_runs(limit)


@router.get("/bridge/runs/{run_id}")
def get_run(request: Request, run_id: str) -> Dict[str, Any]:
    return _desktop(request).engine.get(run_id, with_log=True)


@router.get("/bridge/runs/{run_id}/events")
def stream_events(
    request: Request,
    run_id: str,
    last_event_id_header: Optional[str] = Header(default=None, alias="Last-Event-ID"),
    last_event_id: Optional[int] = Query(default=None),
) -> StreamingResponse:
    """Server-Sent Events with ``Last-Event-ID`` resume support.

    The console subscribes with ``fetch`` (so the bearer token stays in a header,
    never in the URL); ``curl`` works the same way.
    """
    app = _desktop(request)
    cursor = 0
    raw = last_event_id_header if last_event_id_header is not None else last_event_id
    if raw is not None and str(raw).strip():
        try:
            cursor = max(0, int(str(raw).strip()))
        except (TypeError, ValueError):
            raise BadRequest("invalid_request", "Last-Event-ID 必须是整数")
    app.engine.get(run_id, with_log=False)  # 404 before the stream starts

    async def event_source() -> AsyncIterator[bytes]:
        yield b"retry: 2000\n\n"
        for event in app.engine.subscribe(run_id, cursor):
            payload = json.dumps(event.get("data") or {}, ensure_ascii=False)
            frame = (
                f"id: {event.get('seq')}\n"
                f"event: {event.get('type')}\n"
                f"data: {payload}\n\n"
            )
            yield frame.encode("utf-8")

    return StreamingResponse(event_source(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.post("/bridge/runs/{run_id}/approve")
def approve_run(request: Request, run_id: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    body = payload or {}
    return _desktop(request).engine.approve(
        run_id,
        str(body.get("approval_id") or ""),
        str(body.get("decision") or ""),
        body.get("reason"),
    )


@router.post("/bridge/runs/{run_id}/cancel")
def cancel_run(request: Request, run_id: str) -> Dict[str, Any]:
    return _desktop(request).engine.cancel(run_id)


__all__ = ["router"]
