"""FastAPI application factory.

Run with `uv run devicehub-server`. Always a single worker: the in-memory
StateStore and the flush loop live in this process (plan 8.2).
"""

import asyncio
import logging
import warnings
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import __version__
from app.api import agent, devices, downloads, health, tasks
from app.api import settings as settings_api
from app.config import Settings
from app.core import dblock
from app.core.backup import BackupService, backup_loop
from app.core.http import BodySizeLimit, SecurityHeaders, validation_error
from app.core.monitor import monitor_loop
from app.core.power import PowerService
from app.core.rollup import maintenance_loop
from app.core.selfmon import SelfMonitor, self_monitor_loop
from app.core.state import StateStore
from app.core.taskguard import TaskGuard
from app.core.wake import WakeService
from app.database import (
    RESTORING,
    interrupted_restore,
    interrupted_restore_message,
    make_engine,
    make_session_factory,
    run_migrations,
)
from app.web import APP_DIR, render_not_found
from app.web import router as web_router

log = logging.getLogger(__name__)


# Fonts never change in place: a new font gets a new file name (see
# static/fonts/README.md), so browsers may keep them for a year without asking.
IMMUTABLE_DIRS = ("fonts",)
IMMUTABLE_CACHE = "public, max-age=31536000, immutable"

# Stopping must finish inside the unit's TimeoutStopSec=20
# (deploy/systemd/devicehub-api.service), or systemd kills the process before
# the last flush. The three waits below add up to 18 s at the very worst;
# tests/test_stop_budget.py keeps them under that limit.
#
# Requests still running when the server is told to stop (a manual backup to
# a hung NAS can take minutes) get this long, then are cancelled.
GRACEFUL_SHUTDOWN_S = 3
# How long to wait for a backup that is writing its local snapshot. Copies to
# the NAS are not waited for.
BACKUP_STOP_WAIT_S = 10
# How long to wait for the rest of the work handed to worker threads. One that
# is stuck (a backup past the wait above, a hung probe) is left running: the
# state is flushed and the lock released without it.
EXECUTOR_STOP_WAIT_S = 5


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


def _check_for_interrupted_restore(db_path: Path) -> None:
    """Refuse to start on a database that a restore was in the middle of replacing.

    Starting anyway would create a new, empty database and carry on as if
    nothing had happened.
    """
    leftovers = interrupted_restore(db_path)
    if leftovers:
        raise RuntimeError(interrupted_restore_message(db_path, leftovers))
    unfinished = db_path.with_name(db_path.name + RESTORING)
    if unfinished.exists():
        # The swap never happened: the database in place is the one from before.
        log.warning(
            "%s is left from a restore that did not finish; the database was not replaced",
            unfinished,
        )


@asynccontextmanager
async def _lifespan(app: FastAPI):
    settings: Settings = app.state.settings
    # Held until shutdown: a second server on the same file, or a restore while
    # this one runs, is refused (core/dblock.py).
    # Through any symbolic link: `devicehub-admin restore` works on the real
    # file and leaves its .restoring and before-restore files beside it.
    db_path = settings.db_path.resolve()
    try:
        db_lock = dblock.acquire(db_path)
    except dblock.DatabaseInUse:
        raise RuntimeError(
            f"{settings.db_path} is in use by another DeviceHub server or a restore"
        ) from None
    engine = None
    loops: list[asyncio.Task] = []
    try:
        _check_for_interrupted_restore(db_path)
        # Atomic per revision, with a copy of the old database first (database.py).
        run_migrations(settings.database_url)
        engine = make_engine(settings.database_url)
        app.state.session_factory = make_session_factory(engine)
        app.state.store = StateStore()
        app.state.store.load(app.state.session_factory)
        # One guard for all remote tasks: a device runs one of them at a time.
        app.state.taskguard = TaskGuard()
        app.state.wake = WakeService(app.state, guard=app.state.taskguard)
        app.state.power = PowerService(app.state, guard=app.state.taskguard)
        app.state.backups = BackupService(settings, app.state.session_factory)
        app.state.selfmon = SelfMonitor(app.state)
        interrupted = app.state.wake.fail_interrupted()
        if interrupted:
            log.warning("closed %d task(s) left unfinished by the previous run", interrupted)
        unfinished = app.state.backups.settle_unfinished()
        if unfinished:
            log.warning("marked %d backup copy(ies) left unfinished as failed", unfinished)

        for loop in (
            _flush_loop(app),
            monitor_loop(app.state),
            maintenance_loop(app.state),
            self_monitor_loop(app.state),
            backup_loop(app.state),
        ):
            loops.append(asyncio.create_task(loop))
    except BaseException:
        # Startup failed after the lock was taken: give back what was taken,
        # so the next attempt (or a restore) is not refused by this process.
        for loop in loops:
            loop.cancel()
        await asyncio.gather(*loops, return_exceptions=True)
        if engine is not None:
            engine.dispose()
        dblock.release(db_lock)
        raise

    try:
        yield
    finally:
        for loop in loops:
            loop.cancel()
        await asyncio.gather(*loops, return_exceptions=True)
        await app.state.wake.shutdown()
        await app.state.power.shutdown()
        # Persist device state first: what follows waits on other threads, and
        # systemd kills the process TimeoutStopSec after SIGTERM. A flush a
        # cancelled loop left running in a worker thread is waited for, not
        # skipped (StateStore.flush runs one at a time; it never needs this loop).
        with suppress(Exception):
            app.state.store.flush(app.state.session_factory)
        # A copy to a hung NAS mount is not waited for (core/backup.py).
        app.state.backups.begin_shutdown()
        # Work the loops handed to worker threads (asyncio.to_thread) is not
        # cancelled with them. Let all of it finish before the engine goes:
        # a connection returned to, or opened from, a disposed engine stays open
        # until garbage collection and keeps the database file in use, which
        # makes `devicehub-admin restore` fail right after a stop on Windows.
        await asyncio.to_thread(app.state.selfmon.stop)
        if not await asyncio.to_thread(app.state.backups.wait, BACKUP_STOP_WAIT_S):
            log.warning("a backup was still running at shutdown")
        with warnings.catch_warnings(record=True) as late:
            warnings.simplefilter("always", RuntimeWarning)
            await asyncio.get_running_loop().shutdown_default_executor(EXECUTOR_STOP_WAIT_S)
        if any(issubclass(w.category, RuntimeWarning) for w in late):
            log.warning(
                "work in a worker thread had not ended %g s into the shutdown; stopping without it",
                EXECUTOR_STOP_WAIT_S,
            )
        # Whatever arrived while waiting.
        with suppress(Exception):
            app.state.store.flush(app.state.session_factory)
        engine.dispose()
        dblock.release(db_lock)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    settings.check()

    # No /docs, /redoc or /openapi.json: they would be served without any
    # authentication to every node on the tailnet.
    app = FastAPI(
        title="DeviceHub",
        version=__version__,
        lifespan=_lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, validation_error)
    # Added last is outermost: the security headers also reach the 413s.
    app.add_middleware(BodySizeLimit, max_bytes=settings.max_body_bytes)
    app.add_middleware(SecurityHeaders)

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
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_S,
        # One line per heartbeat and per 5 s poll would go to journald on the
        # microSD card. Refused requests are logged by the server itself.
        access_log=False,
    )


if __name__ == "__main__":
    run()
