"""Remote tasks: wake, sleep and shut down a device, and read what happened
(plan 6.1, 6.2, 7.2)."""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import select

from app.core.auth import require_dashboard_write, require_user
from app.core.power import PowerUnavailable
from app.core.timeutil import utcnow
from app.core.wake import WakeUnavailable
from app.models import SOURCE_WEB, Device, Task
from app.schemas.ids import RowId, RowIdFilter
from app.schemas.task import AbortOut, PowerCheckOut, TaskListOut, TaskOut

router = APIRouter(prefix="/api", tags=["tasks"])

User = Annotated[str, Depends(require_user)]


def _out(task: Task, device_name: str | None) -> TaskOut:
    fields = {name: getattr(task, name) for name in TaskOut.model_fields if name != "device_name"}
    return TaskOut(**fields, device_name=device_name)


def _device_name(request: Request, device_id: int) -> str | None:
    with request.app.state.session_factory() as session:
        return session.scalar(select(Device.name).where(Device.id == device_id))


@router.post(
    "/devices/{device_id}/wake",
    response_model=TaskOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_dashboard_write)],
)
async def wake_device(
    device_id: RowId, request: Request, response: Response, user: User
) -> TaskOut:
    """Wake a device and track whether it really comes up.

    202 with the new task; 200 with the unfinished one when a wake of this
    device is already running. Poll GET /api/tasks/{id} for the result.
    """
    try:
        task, created = await request.app.state.wake.request(device_id, user, SOURCE_WEB)
    except LookupError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "device not found") from None
    except WakeUnavailable as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from None
    if not created:
        response.status_code = status.HTTP_200_OK
    # Async because request() starts the runner on the event loop; database
    # work stays off the loop (request() does its own in a thread too).
    name = await asyncio.to_thread(_device_name, request, device_id)
    return _out(task, name)


@router.post(
    "/devices/{device_id}/sleep",
    response_model=TaskOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_dashboard_write)],
)
async def sleep_device(
    device_id: RowId, request: Request, response: Response, user: User
) -> TaskOut:
    """Put a device to sleep over the SSH control channel and track whether it goes.

    202 with the new task; 200 with the unfinished one when a sleep of this
    device is already running; 409 when it is not set up for it or another
    task of it is running. Poll GET /api/tasks/{id} for the result.
    """
    try:
        task, created = await request.app.state.power.request_sleep(device_id, user, SOURCE_WEB)
    except LookupError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "device not found") from None
    except PowerUnavailable as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from None
    if not created:
        response.status_code = status.HTTP_200_OK
    name = await asyncio.to_thread(_device_name, request, device_id)
    return _out(task, name)


@router.post(
    "/devices/{device_id}/shutdown",
    response_model=TaskOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_dashboard_write)],
)
async def shutdown_device(
    device_id: RowId, request: Request, response: Response, user: User
) -> TaskOut:
    """Shut a device down over the SSH control channel, gracefully.

    A countdown of 20 seconds starts on the device; until about 17 seconds in,
    POST .../shutdown/abort cancels it. A program with unsaved data can block
    the shutdown: the task then waits (status awaiting_confirmation) for
    POST .../shutdown/force. 202 with the new task; 200 with the unfinished one
    when a shutdown of this device is already running; 409 when the device is
    not set up for it or another task of it is running.
    """
    try:
        task, created = await request.app.state.power.request_shutdown(device_id, user, SOURCE_WEB)
    except LookupError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "device not found") from None
    except PowerUnavailable as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from None
    if not created:
        response.status_code = status.HTTP_200_OK
    name = await asyncio.to_thread(_device_name, request, device_id)
    return _out(task, name)


@router.post(
    "/devices/{device_id}/shutdown/abort",
    response_model=AbortOut,
    dependencies=[Depends(require_dashboard_write)],
)
async def abort_shutdown(device_id: RowId, request: Request, user: User) -> AbortOut:
    """Cancel a shutdown that is counting down (or blocked), whoever started it.

    Always a 200 with what happened: aborted, nothing_pending (too late: the
    countdown is over), failed, unknown (timed out) or offline (the device does
    not answer, so nothing was sent).
    """
    try:
        result = await request.app.state.power.abort(device_id, user)
    except LookupError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "device not found") from None
    except PowerUnavailable as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from None
    return AbortOut(outcome=result.outcome, message=result.message)


@router.post(
    "/devices/{device_id}/shutdown/force",
    response_model=TaskOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_dashboard_write)],
)
async def force_shutdown(device_id: RowId, request: Request, user: User) -> TaskOut:
    """Confirm a forced shutdown. Unsaved data of the programs on the device is lost.

    Only a shutdown that a program blocked (status awaiting_confirmation) can be
    forced; 409 otherwise, a second click included.
    """
    try:
        task = await request.app.state.power.confirm_force(device_id, user)
    except LookupError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "device not found") from None
    except PowerUnavailable as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from None
    name = await asyncio.to_thread(_device_name, request, device_id)
    return _out(task, name)


@router.post(
    "/devices/{device_id}/power/check",
    response_model=PowerCheckOut,
    dependencies=[Depends(require_dashboard_write)],
)
async def check_power_channel(device_id: RowId, request: Request, user: User) -> PowerCheckOut:
    """Send `ping` over the SSH control channel and report whether powerctl answered.

    Changes nothing on the device. Takes up to about 15 seconds when the device
    does not answer; the result is always a 200 with ok true or false.
    """
    try:
        result = await request.app.state.power.check(device_id, user)
    except LookupError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "device not found") from None
    except PowerUnavailable as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from None
    return PowerCheckOut(ok=result.ok, message=result.message)


@router.get("/tasks", response_model=TaskListOut)
def list_tasks(
    request: Request,
    _user: User,
    device_id: RowIdFilter = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> TaskListOut:
    """Tasks, newest first; optionally those of one device."""
    query = select(Task, Device.name).join(Device, Device.id == Task.device_id)
    if device_id is not None:
        query = query.where(Task.device_id == device_id)
    with request.app.state.session_factory() as session:
        rows = session.execute(query.order_by(Task.id.desc()).limit(limit)).all()
    return TaskListOut(server_time=utcnow(), tasks=[_out(task, name) for task, name in rows])


@router.get("/tasks/{task_id}", response_model=TaskOut)
def get_task(task_id: RowId, request: Request, _user: User) -> TaskOut:
    with request.app.state.session_factory() as session:
        task = session.get(Task, task_id)
        if task is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "task not found")
    return _out(task, _device_name(request, task.device_id))
