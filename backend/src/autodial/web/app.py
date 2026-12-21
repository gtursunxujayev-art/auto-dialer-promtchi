from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from autodial.accounts import ClientPool
from autodial.clock import Clock, SystemClock
from autodial.config import Settings, get_settings
from autodial.db import make_engine, make_session_factory
from autodial.logging import configure_logging
from autodial.runtime import Runtime
from autodial.web import hooks, oauth, private, widget_api
from autodial.web.guards import Guards
from autodial.web.widget_auth import DISPOSABLE_TOKEN_HEADER, AdminCache

# The widget runs inside any customer's amoCRM: https://<subdomain>.amocrm.ru and friends.
AMO_ORIGINS = r"^https://[a-z0-9][a-z0-9-]*\.(amocrm\.ru|amocrm\.com|kommo\.com)$"


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    engine: AsyncEngine | None = None
    if app.state.session_factory is None:
        engine = make_engine(settings.database_url)
        app.state.session_factory = make_session_factory(engine)
    if app.state.clients is None:
        app.state.clients = ClientPool(settings, app.state.session_factory, app.state.clock)
    runtime = Runtime(settings, app.state.session_factory, app.state.clients, app.state.clock)
    try:
        await runtime.start()
        app.state.runtime = runtime
        yield
    finally:
        await runtime.stop()
        app.state.runtime = None
        await app.state.clients.aclose()
        if engine is not None:
            await engine.dispose()


def create_app(
    settings: Settings,
    *,
    start_background: bool = True,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    clock: Clock | None = None,
    clients: ClientPool | None = None,
) -> FastAPI:
    app = FastAPI(
        title="autodial",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=_lifespan if start_background else None,
    )
    app.state.settings = settings
    app.state.session_factory = session_factory
    app.state.clock = clock or SystemClock()
    app.state.clients = clients
    app.state.runtime = None
    app.state.widget_admin_cache = AdminCache()
    # Inside CORS, so an early 413 still carries the CORS headers the widget needs to read it;
    # its own headers go on every other answer, errors included.
    app.add_middleware(Guards)
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=AMO_ORIGINS,
        allow_methods=["GET", "PUT", "POST", "DELETE"],
        allow_headers=[DISPOSABLE_TOKEN_HEADER, "Content-Type"],
    )
    app.add_api_route("/", _root, methods=["GET"], include_in_schema=False, response_model=None)
    app.add_api_route("/health/live", _live, methods=["GET"], include_in_schema=False)
    app.add_api_route("/health", _health, methods=["GET"], include_in_schema=False)
    app.include_router(hooks.router)
    app.include_router(oauth.router)
    app.include_router(private.router)
    app.add_exception_handler(private.Refusal, private.refusal_response)
    app.include_router(widget_api.router)
    return app


async def _root(request: Request) -> Response | dict[str, str]:
    # amoCRM sends an integration's authorization code to whatever redirect address the
    # integration has; an admin may type this server's bare address instead of the callback.
    q = request.query_params
    if "code" in q or "error" in q:
        return await oauth.oauth_callback(
            request,
            code=q.get("code"),
            referer=q.get("referer"),
            client_id=q.get("client_id"),
            error=q.get("error"),
        )
    return {
        "service": "Auto-dial backend (promtchi)",
        "status": "running",
        "health": "/health",
        "ui": "the amoCRM widget talks to /widget/api",
    }


async def _live() -> dict[str, str]:
    return {"status": "ok"}


async def _health(request: Request) -> dict[str, Any]:
    """Whether the database answers, nothing more: the page is public, so it tells nobody how
    many clients the service has or how many need reconnecting."""
    state = request.app.state
    out: dict[str, Any] = {"database": False}
    sessions = state.session_factory
    if sessions is not None:
        try:
            async with sessions() as session:
                await session.execute(text("SELECT 1"))
                out["database"] = True
        except Exception as exc:
            out["database_error"] = type(exc).__name__
    out["worker"] = state.runtime is not None
    out["status"] = "ok" if out["database"] else "degraded"
    return out


def app_factory() -> FastAPI:
    """Entry point for `uvicorn --factory autodial.web.app:app_factory`."""
    settings = get_settings()
    configure_logging("INFO", secrets=settings.secrets())
    return create_app(settings)
