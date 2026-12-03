"""Shared FastAPI dependencies and the single bearer-auth dependency factory."""
from __future__ import annotations

from typing import Any, Callable, Optional

from fastapi import Header, Request

from .config import ConfigStore
from .errors import Unauthorized
from .security import parse_bearer, token_matches


def get_app_state(request: Request) -> Any:
    return request.app.state.desktop


def get_store(request: Request) -> ConfigStore:
    return request.app.state.desktop.store


def build_auth_dependency(store: ConfigStore) -> Callable:
    """Bearer auth for every ``/api/v1/*`` route except ``/health``.

    A non-ASCII header can never escape as a 500: :func:`token_matches` is a
    total function over arbitrary text, and the failure path always raises
    :class:`Unauthorized` (HTTP 401).
    """

    async def dependency(
        authorization: Optional[str] = Header(default=None),
        x_api_token: Optional[str] = Header(default=None),
    ) -> str:
        candidate = parse_bearer(authorization)
        if candidate is None:
            candidate = parse_bearer(x_api_token)
        expected = store.config.api_token
        if not token_matches(candidate, expected):
            raise Unauthorized()
        return candidate or ""

    return dependency


def auth_ok(store: ConfigStore, authorization: Optional[str], x_api_token: Optional[str] = None) -> bool:
    candidate = parse_bearer(authorization) or parse_bearer(x_api_token)
    return token_matches(candidate, store.config.api_token)
