"""Stopping the server always ends with the last flush and the lock released,
inside the time systemd gives it (2026-12 review P2-10)."""

import asyncio
import re
import threading
import time

from fastapi.testclient import TestClient

from app import main
from app.config import REPO_ROOT
from app.core import dblock
from app.main import create_app
from conftest import make_settings

UNIT = REPO_ROOT / "deploy" / "systemd" / "devicehub-api.service"


def _timeout_stop_sec() -> int:
    match = re.search(r"^TimeoutStopSec=(\d+)$", UNIT.read_text(encoding="utf-8"), re.MULTILINE)
    assert match, f"no TimeoutStopSec in {UNIT}"
    return int(match.group(1))


def test_the_waits_fit_inside_the_units_stop_timeout():
    waits = main.GRACEFUL_SHUTDOWN_S + main.BACKUP_STOP_WAIT_S + main.EXECUTOR_STOP_WAIT_S
    # Room left for the flushes and closing the database.
    assert waits <= _timeout_stop_sec() - 2


def test_requests_get_a_bounded_time_to_finish(tmp_path, monkeypatch):
    got = {}
    monkeypatch.setattr(main.uvicorn, "run", lambda *args, **kwargs: got.update(kwargs))
    monkeypatch.setattr(main, "Settings", lambda: make_settings(tmp_path))

    main.run()

    assert got["timeout_graceful_shutdown"] == main.GRACEFUL_SHUTDOWN_S
    assert got["workers"] == 1


def test_a_stuck_worker_thread_does_not_stop_the_last_flush(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(main, "BACKUP_STOP_WAIT_S", 0.1)
    monkeypatch.setattr(main, "EXECUTOR_STOP_WAIT_S", 0.3)
    release = threading.Event()
    flushes: list[bool] = []
    unlocked: list[bool] = []
    real_release = dblock.release

    def release_lock(lock) -> None:
        unlocked.append(not release.is_set())
        real_release(lock)

    monkeypatch.setattr(main.dblock, "release", release_lock)
    settings = make_settings(tmp_path)
    try:
        with TestClient(create_app(settings)) as client:
            store = client.app.state.store
            real_flush = store.flush

            def flush(session_factory):
                # Whether the stuck thread was still stuck at this flush.
                flushes.append(not release.is_set())
                return real_flush(session_factory)

            monkeypatch.setattr(store, "flush", flush)

            async def stick() -> None:
                # Handed to the default executor and never awaited, like a probe
                # stuck in getaddrinfo.
                asyncio.get_running_loop().run_in_executor(None, release.wait, 30)

            client.portal.call(stick)
            # Lets the thread go well after the shutdown should have finished;
            # the event loop's own close waits for it.
            threading.Timer(5, release.set).start()
            started = time.monotonic()
        # Both flushes ran, and the lock was given back, while the thread was
        # still stuck.
        assert flushes == [True, True]
        assert unlocked == [True]
    finally:
        release.set()
    assert time.monotonic() - started < 30
    assert "worker thread had not ended" in caplog.text
