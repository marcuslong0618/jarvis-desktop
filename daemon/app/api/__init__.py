"""Router assembly: one versioned surface, two public endpoints.

``/health`` stays public so the console can render a "daemon reachable, token
required" screen before it holds a token. ``/pairing/claim`` is public because the
one-shot pairing code is itself the credential (see ``services/pairing.py``).
Everything else requires the bearer token.
"""
from __future__ import annotations

from typing import Callable

from fastapi import APIRouter, Depends

from . import bridge, cost, memory, models, pairing, system

API_PREFIX = "/api/v1"


def build_api_router(auth_dependency: Callable) -> APIRouter:
    api = APIRouter(prefix=API_PREFIX)
    api.include_router(system.health_router)
    api.include_router(pairing.public_router)
    for module in (system, memory, cost, models, bridge, pairing):
        router = getattr(module, "router", None)
        if router is None:
            continue
        api.include_router(router, dependencies=[Depends(auth_dependency)])
    return api


__all__ = ["build_api_router", "API_PREFIX"]
