"""CC Switch cost endpoints (contract 2.3)."""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Query, Request

from ..container import DesktopApp
from ..errors import BadRequest
from ..services.cc_switch import (
    build_logs,
    build_summary,
    build_sync_payload,
    resolve_db_path,
)

router = APIRouter(tags=["cost"])


def _desktop(request: Request) -> DesktopApp:
    return request.app.state.desktop


@router.get("/cost/summary")
def cost_summary(request: Request, days: int = Query(default=30)) -> Dict[str, Any]:
    app = _desktop(request)
    cfg = app.store.config
    return build_summary(
        resolve_db_path(cfg.cc_switch_db_path),
        days,
        budget_daily_usd=cfg.budget_daily_usd,
        budget_monthly_usd=cfg.budget_monthly_usd,
        usd_to_cny_rate=cfg.usd_to_cny_rate,
    )


@router.get("/cost/logs")
def cost_logs(
    request: Request,
    limit: int = Query(default=50),
    app_type: Optional[str] = Query(default=None),
    provider_id: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    app = _desktop(request)
    try:
        return build_logs(
            resolve_db_path(app.store.config.cc_switch_db_path), limit, app_type, provider_id
        )
    except ValueError as exc:
        raise BadRequest("invalid_request", str(exc)) from exc


@router.get("/cost/sync-payload")
def cost_sync_payload(request: Request, since_ts: int = Query(default=0)) -> Dict[str, Any]:
    app = _desktop(request)
    cfg = app.store.config
    payload = build_sync_payload(
        resolve_db_path(cfg.cc_switch_db_path), since_ts, device_id=cfg.node_id
    )
    payload["target_hub_url"] = cfg.linux_hub_url
    return payload


__all__ = ["router"]
