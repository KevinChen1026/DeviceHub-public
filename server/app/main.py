"""FastAPI application factory.

Run with `uv run devicehub-server`. Always a single worker: the in-memory
StateStore and the flush loop live in this process (plan 8.2).
"""

import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import __version__
from app.api import agent, devices, downloads, health, tasks
from app.api import settings as settings_api
from app.config import Settings
from app.core import dblock
from app.core.backup import BackupService, backup_loop
from app.core.monitor import monitor_loop
from app.core.rollup import maintenance_loop
from app.core.selfmon import SelfMonitor, self_monitor_loop
from app.core.state import StateStore
from app.core.wake import WakeService
from app.database import make_engine, make_session_factory, run_migrations
from app.web import APP_DIR, render_not_found
from app.web import router as web_router

log = logging.getLogger(__name__)


# Fonts never change in place: a new font gets a new file name (see
# static/fonts/README.md), so browsers may keep them for a year without asking.
IMMUTABLE_DIRS = ("fonts",)
IMMUTABLE_CACHE = "public, max-age=31536000, immutable"


class RevalidatedStaticFiles(StaticFiles):
    """Static files the browser must revalidate before reuse, except fonts.

    CSS and JS names carry no version, so without this a browser keeps using a
    cached stylesheet or script after an update and draws new pages with old
    assets. `no-cache` still allows caching: unchanged files cost one 304 round
    trip. Fonts are large and fixed, so they skip even that round trip.
    """

    def file_response(self, full_path, *args, **kwargs):
        response = super().file_response(full_path, *args, **kwargs)
        relative = Path(full_path).resolve().relative_to(APP_DIR / "static")
        immutable = relative.parts and relative.parts[0] in IMMUTABLE_DIRS
        response.headers["Cache-Control"] = IMMUTABLE_CACHE if immutable else "no-cache"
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
    # Held until shutdown: a second server on the same file, or a restore while
    # this one runs, is refused (core/dblock.py).
    try:
        db_lock = dblock.acquire(settings.db_path)
    except dblock.DatabaseInUse:
        raise RuntimeError(
            f"{settings.db_path} is in use by another DeviceHub server or a restore"
        ) from None
    run_migrations(settings.database_url)
    engine = make_engine(settings.database_url)
    app.state.session_factory = make_session_factory(engine)
    app.state.store = StateStore()
    app.state.store.load(app.state.session_factory)
    app.state.wake = WakeService(app.state)
    app.state.backups = BackupService(settings, app.state.session_factory)
    app.state.selfmon = SelfMonitor(app.state)
    interrupted = app.state.wake.fail_interrupted()
    if interrupted:
        log.warning("closed %d task(s) left unfinished by the previous run", interrupted)

    loops = [
        asyncio.create_task(_flush_loop(app)),
        asyncio.create_task(monitor_loop(app.state)),
        asyncio.create_task(maintenance_loop(app.state)),
        asyncio.create_task(self_monitor_loop(app.state)),
        asyncio.create_task(backup_loop(app.state)),
    ]
    try:
        yield
    finally:
        for loop in loops:
            loop.cancel()
        await asyncio.gather(*loops, return_exceptions=True)
        await app.state.wake.shutdown()
        # Work the loops handed to worker threads (asyncio.to_thread) is not
        # cancelled with them. Let all of it finish before the engine goes:
        # a connection returned to, or opened from, a disposed engine stays open
        # until garbage collection and keeps the database file in use, which
        # makes `devicehub-admin restore` fail right after a stop on Windows.
        await asyncio.to_thread(app.state.selfmon.stop)
        await asyncio.to_thread(app.state.backups.wait)
        await asyncio.get_running_loop().shutdown_default_executor()
        # Persist whatever arrived since the last tick before shutting down.
        with suppress(Exception):
            app.state.store.flush(app.state.session_factory)
        engine.dispose()
        dblock.release(db_lock)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    settings.check()

    app = FastAPI(title="DeviceHub", version=__version__, lifespan=_lifespan)
    app.state.settings = settings
    app.add_exception_handler(StarletteHTTPException, _http_error)

    app.include_router(health.router)
    app.include_router(agent.router)
    app.include_router(devices.router)
    app.include_router(tasks.router)
    app.include_router(settings_api.router)
    app.include_router(downloads.router)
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
