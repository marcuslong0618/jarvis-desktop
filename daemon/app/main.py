"""FastAPI application factory + ``python -m app`` entry point.

Serves three things from one origin on ``127.0.0.1``:

* ``/api/v1/*``      the typed JSON + SSE API (bearer auth except ``/health``)
* ``/``              the built React console from ``web/dist``
* ``/<asset path>``  hashed static assets, with SPA fallback to ``index.html``
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .api import build_api_router
from .config import ConfigError, ConfigStore
from .container import DesktopApp
from .deps import build_auth_dependency
from .errors import ApiError
from .services.runtime import is_within

LOGGER = logging.getLogger("jarvis.desktop")


class UTF8JSONResponse(JSONResponse):
    """``application/json; charset=utf-8`` for every JSON response.

    JSON is UTF-8 by definition (RFC 8259 §8.1), but ``charset`` is still what old
    clients look at. Windows PowerShell 5.1 is the one that matters here: with a bare
    ``application/json`` its ``Invoke-RestMethod`` decodes the body as the OEM code
    page, so the launcher's own address list (and any Chinese message in an error
    envelope) prints as mojibake. FastAPI only emits the charset when told to.
    """

    media_type = "application/json; charset=utf-8"


def web_dist_dir() -> Path:
    """``web/dist`` next to the daemon package.

    Works in both layouts: the standalone repo has ``daemon/app`` and ``web`` as
    siblings of the repo root, and the monorepo has ``desktop/daemon/app`` and
    ``desktop/web``. Both resolve to ``<layout root>/web/dist``.
    """
    return Path(__file__).resolve().parents[2] / "web" / "dist"


def _repo_root() -> Path:
    """Nearest ancestor holding a ``.git`` entry, else the package's desktop dir."""
    start = Path(__file__).resolve()
    for candidate in [start, *start.parents]:
        if (candidate / ".git").exists():
            return candidate
    return start.parents[2]


def build_hint() -> str:
    """Path-correct build instruction for the "console not built" placeholder.

    The daemon ships both inside a monorepo (``desktop/web``) and as a standalone
    repository (``web``), so the directory is derived, never hardcoded.
    """
    try:
        rel = web_dist_dir().parent.relative_to(_repo_root())
        where = str(rel)
    except ValueError:
        where = "web"
    return f"cd {where} && npm install && npm run build"


def create_app(store: Optional[ConfigStore] = None, desktop: Optional[DesktopApp] = None) -> FastAPI:
    store = store or ConfigStore()
    desktop = desktop or DesktopApp(store)
    auth_dependency = build_auth_dependency(store)

    app = FastAPI(
        title="Jarvis Desktop V1",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        # Default FastAPI emits bare `application/json`. Starlette then omits the
        # `charset` parameter, and Windows PowerShell 5.1's Invoke-RestMethod — the
        # launcher's own health probe, and the documented way to drive this API from
        # Windows — falls back to the OEM code page and prints Chinese text as
        # mojibake. Declaring UTF-8 is correct for everyone: JSON is UTF-8 by RFC 8259.
        default_response_class=UTF8JSONResponse,
    )
    app.state.desktop = desktop
    app.state.store = store

    _register_error_handlers(app)
    app.include_router(build_api_router(auth_dependency))
    _mount_console(app)

    @app.on_event("startup")
    def _startup() -> None:  # pragma: no cover - lifecycle hook
        # Adapter discovery shells out to `<cli> --version`, which costs seconds on
        # a cold cache. Warm it off the request path so the console's first paint
        # and the launcher's health probe are immediately fast.
        import threading

        threading.Thread(target=_warm, name="adapter-warmup", daemon=True).start()

    def _warm() -> None:  # pragma: no cover - background warmup
        try:
            desktop.registry.discover(refresh=True)
        except Exception:
            LOGGER.debug("adapter warmup failed", exc_info=True)

    @app.on_event("shutdown")
    def _shutdown() -> None:  # pragma: no cover - lifecycle hook
        desktop.shutdown()

    return app


def _register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> UTF8JSONResponse:
        return UTF8JSONResponse(status_code=exc.status, content=exc.to_payload())

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> UTF8JSONResponse:
        return UTF8JSONResponse(
            status_code=400,
            content={
                "error": {
                    "code": "invalid_request",
                    "message": "请求参数校验失败",
                    "detail": [
                        {"loc": list(err.get("loc", [])), "msg": str(err.get("msg", ""))}
                        for err in exc.errors()[:8]
                    ],
                }
            },
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> UTF8JSONResponse:
        detail = exc.detail if isinstance(exc.detail, str) else "请求失败"
        return UTF8JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": f"http_{exc.status_code}", "message": detail}},
        )

    @app.exception_handler(ConfigError)
    async def _config_error(_: Request, exc: ConfigError) -> UTF8JSONResponse:
        return UTF8JSONResponse(
            status_code=500,
            content={"error": {"code": "config_error", "message": str(exc)}},
        )

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> UTF8JSONResponse:  # pragma: no cover
        LOGGER.exception("unhandled error: %s", type(exc).__name__)
        # Never echo internals: a traceback can contain a token or a key.
        return UTF8JSONResponse(
            status_code=500,
            content={"error": {"code": "internal_error", "message": "服务内部错误"}},
        )


def _mount_console(app: FastAPI) -> None:
    dist = web_dist_dir()
    if not (dist / "index.html").is_file():
        @app.get("/", include_in_schema=False)
        def _placeholder() -> UTF8JSONResponse:
            return UTF8JSONResponse(
                status_code=200,
                content={
                    "service": "jarvis-desktop",
                    "version": __version__,
                    "console": "not_built",
                    "hint": build_hint(),
                    "health": "/api/v1/health",
                },
            )

        return

    assets = dist / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets)), name="assets")

    @app.get("/", include_in_schema=False)
    def _index() -> FileResponse:
        return FileResponse(str(dist / "index.html"), media_type="text/html")

    @app.get("/{full_path:path}", include_in_schema=False)
    def _spa(full_path: str) -> Any:
        if full_path.startswith("api/"):
            return UTF8JSONResponse(
                status_code=404, content={"error": {"code": "not_found", "message": "路径不存在"}}
            )
        candidate = dist / full_path
        try:
            if candidate.is_file() and is_within(str(dist), str(candidate)):
                return FileResponse(str(candidate))
        except OSError:
            pass
        return FileResponse(str(dist / "index.html"), media_type="text/html")


def log_level() -> str:
    """Normalise JARVIS_DESKTOP_LOG_LEVEL for both logging and uvicorn.

    ``logging.basicConfig`` rejects lowercase names (``ValueError: Unknown level:
    'info'``) while uvicorn wants them lowercase — so the two consumers are fed
    from one validated value.
    """
    raw = (os.environ.get("JARVIS_DESKTOP_LOG_LEVEL") or "info").strip().lower()
    if raw not in ("critical", "error", "warning", "info", "debug"):
        raw = "info"
    return raw


def main() -> None:  # pragma: no cover - process entry
    import uvicorn

    level = log_level()
    logging.basicConfig(level=getattr(logging, level.upper(), logging.INFO))
    store = ConfigStore()
    app = create_app(store)
    cfg = store.config
    uvicorn.run(
        app,
        host=cfg.listen_host,
        port=cfg.listen_port,
        log_level=level,
        access_log=False,
    )


if __name__ == "__main__":  # pragma: no cover
    main()
