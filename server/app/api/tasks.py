"""Remote tasks: start a Wake-on-LAN and read what happened (plan 6.1, 7.2)."""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import select

from app.core.auth import require_dashboard_write, require_user
from app.core.timeutil import utcnow
from app.core.wake import WakeUnavailable
from app.models import SOURCE_WEB, Device, Task
from app.schemas.task import TaskListOut, TaskOut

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
async def wake_device(device_id: int, request: Request, response: Response, user: User) -> TaskOut:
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


@router.get("/tasks", response_model=TaskListOut)
def list_tasks(
    request: Request,
    _user: User,
    device_id: int | None = None,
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
def get_task(task_id: int, request: Request, _user: User) -> TaskOut:
    with request.app.state.session_factory() as session:
        task = session.get(Task, task_id)
        if task is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "task not found")
    return _out(task, _device_name(request, task.device_id))
