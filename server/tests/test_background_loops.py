"""Each background loop keeps running after one of its iterations raises.

The other tests set every interval to 3600, so a loop body runs once and what
happens after a failure is never seen. Here the loop coroutines are driven with
tiny intervals and a body that fails first; the test waits for the body to be
called again (a count, not a duration) and only then stops the loop.
"""

import asyncio
import sqlite3
from types import SimpleNamespace

import pytest

from app import main
from app.core import backup, monitor, rollup, selfmon

TINY_S = 0.002
FAILURES = 2
CALLS = FAILURES + 3
# Only a bound for a loop that has died, never something a passing test waits for.
GIVE_UP_S = 10


class Body:
    """Stands in for what a loop calls: fails the first `failures` times."""

    def __init__(self, failures: int = FAILURES) -> None:
        self.failures = failures
        self.calls = 0

    def __call__(self, *args, **kwargs):
        self.calls += 1
        if self.calls <= self.failures:
            # Not only the errors a body is expected to raise.
            if self.calls % 2:
                raise RuntimeError("boom")
            raise sqlite3.OperationalError("database is locked")

    async def acall(self, *args, **kwargs):
        return self(*args, **kwargs)


async def drive(loop_coroutine, body: Body, calls: int = CALLS) -> None:
    task = asyncio.create_task(loop_coroutine)
    try:
        async with asyncio.timeout(GIVE_UP_S):
            while body.calls < calls:
                assert not task.done(), f"the loop ended after {body.calls} call(s): {task}"
                await asyncio.sleep(TINY_S)
        # Still running, not merely past its Nth call.
        assert not task.done()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert body.calls >= calls


def settings(**intervals) -> SimpleNamespace:
    values = {
        "flush_interval_s": TINY_S,
        "probe_interval_s": TINY_S,
        "rollup_interval_s": TINY_S,
        "rollup_on_start": True,
        "self_interval_s": TINY_S,
    }
    values.update(intervals)
    return SimpleNamespace(**values)


def test_flush_loop_keeps_flushing_after_a_failed_flush():
    body = Body()
    app = SimpleNamespace(
        state=SimpleNamespace(
            settings=settings(),
            store=SimpleNamespace(flush=body),
            session_factory=object(),
        )
    )

    asyncio.run(drive(main._flush_loop(app), body))


def test_monitor_loop_keeps_running_after_a_failed_tick(monkeypatch):
    body = Body()
    monkeypatch.setattr(monitor, "run_checks", body.acall)

    asyncio.run(drive(monitor.monitor_loop(SimpleNamespace(settings=settings())), body))


@pytest.mark.parametrize("on_start", [True, False])
def test_maintenance_loop_keeps_running_after_a_failed_run(monkeypatch, on_start):
    body = Body()

    class FakeMaintenance:
        def __init__(self, _settings) -> None:
            pass

        def run(self, _session_factory):
            body(_session_factory)

    monkeypatch.setattr(rollup, "Maintenance", FakeMaintenance)
    state = SimpleNamespace(settings=settings(rollup_on_start=on_start), session_factory=object())

    asyncio.run(drive(rollup.maintenance_loop(state), body))


def test_self_monitor_loop_keeps_running_after_a_failed_tick():
    body = Body()
    state = SimpleNamespace(settings=settings(), selfmon=SimpleNamespace(tick=body))

    asyncio.run(drive(selfmon.self_monitor_loop(state), body))


def test_backup_loop_keeps_running_after_a_failed_check(monkeypatch):
    body = Body()
    monkeypatch.setattr(backup, "TICK_S", TINY_S)
    state = SimpleNamespace(backups=SimpleNamespace(run_if_due=body))

    asyncio.run(drive(backup.backup_loop(state), body))


def test_a_loop_that_ends_is_noticed_by_the_driver():
    """The driver itself: a loop that returns after one failure must fail the test."""
    body = Body(failures=1)

    async def one_shot():
        try:
            body()
        except RuntimeError:
            return

    with pytest.raises(AssertionError, match="loop ended"):
        asyncio.run(drive(one_shot(), body))
