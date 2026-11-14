"""FastAPI application factory.

Run with `uv run devicehub-server`. Always a single worker: the in-memory
StateStore and the flush loop live in this process (plan 8.2).
"""

import asyncio
import logging
from contextlib import asynccontextmanager, suppress

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api import agent, devices, health
from app.config import Settings
from app.core.monitor import monitor_loop
from app.core.rollup import maintenance_loop
from app.core.state import StateStore
from app.database import make_engine, make_session_factory, run_migrations
from app.web import APP_DIR, render_not_found
from app.web import router as web_router

log = logging.getLogger(__name__)


class RevalidatedStaticFiles(StaticFiles):
    """Static files the browser must revalidate before reuse.

    File names carry no version, so without this a browser keeps using a cached
    stylesheet or script after an update and draws new pages with old assets.
    `no-cache` still allows caching: unchanged files cost one 304 round trip.
    """

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


# Paths whose 404s stay machine-readable instead of getting the HTML page.
_PLAIN_404_PREFIXES = ("/api/", "/static/")


async def _http_error(request: Request, exc: StarletteHTTPException):
    if exc.status_code == 404 and not request.url.path.startswith(_PLAIN_404_PREFIXES):
        return render_not_found(request)
    return await http_exception_handler(request, exc)


async def _flush_loop(app: FastAPI) -> None:
    interval = app.state.settings.flush_interval_s
    while True:
        await asyncio.sleep(interval)
        # A failed flush is logged by the store and retried on the next tick.
        with suppress(Exception):
            await asyncio.to_thread(app.state.store.flush, app.state.session_factory)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    settings: Settings = app.state.settings
    run_migrations(settings.database_url)
    engine = make_engine(settings.database_url)
    app.state.session_factory = make_session_factory(engine)
    app.state.store = StateStore()
    app.state.store.load(app.state.session_factory)

    tasks = [
        asyncio.create_task(_flush_loop(app)),
        asyncio.create_task(monitor_loop(app.state)),
        asyncio.create_task(maintenance_loop(app.state)),
    ]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # Persist whatever arrived since the last tick before shutting down.
        with suppress(Exception):
            app.state.store.flush(app.state.session_factory)
        engine.dispose()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    settings.check()

    app = FastAPI(title="DeviceHub", version="0.1.0", lifespan=_lifespan)
    app.state.settings = settings
    app.add_exception_handler(StarletteHTTPException, _http_error)

    app.include_router(health.router)
    app.include_router(agent.router)
    app.include_router(devices.router)
    app.include_router(web_router)
    app.mount("/static", RevalidatedStaticFiles(directory=APP_DIR / "static"), name="static")
    return app


def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = Settings()
    settings.check()
    if settings.dev_user:
        log.warning("DEV_USER is set: user authentication is bypassed (development only)")
    uvicorn.run(
        "app.main:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
        workers=1,
    )


if __name__ == "__main__":
    run()
