"""Router assembly: one versioned surface, exactly one public endpoint (health)."""
from __future__ import annotations

from typing import Callable

from fastapi import APIRouter, Depends

from . import bridge, cost, memory, models, system

API_PREFIX = "/api/v1"


def build_api_router(auth_dependency: Callable) -> APIRouter:
    api = APIRouter(prefix=API_PREFIX)
    # /health stays unauthenticated: the console must be able to render a
    # "daemon reachable, token required" screen before it holds a token.
    api.include_router(system.health_router)
    for module in (system, memory, cost, models, bridge):
        api.include_router(module.router, dependencies=[Depends(auth_dependency)])
    return api


__all__ = ["build_api_router", "API_PREFIX"]
