import asyncio
import json
from collections.abc import AsyncGenerator

import attr
from litestar import get
from litestar import post
from litestar.exceptions import HTTPException
from litestar.response import Response
from litestar.response import ServerSentEvent
from litestar.response.sse import ServerSentEventMessage
from litestar.status_codes import HTTP_204_NO_CONTENT
from litestar.status_codes import HTTP_404_NOT_FOUND
from litestar.status_codes import HTTP_409_CONFLICT
from litestar.status_codes import HTTP_500_INTERNAL_SERVER_ERROR

from server.datatypes import CommandRequest
from server.datatypes import RunningState
from server.datatypes import ServerPerfStats
from server.process import ServerProcess
from server.sessions import read_session_log
from server.state import AppState


def _running_message(app_state: AppState) -> ServerSentEventMessage:
    return ServerSentEventMessage(data=json.dumps([attr.asdict(p.state()) for p in app_state.processes]))


def _require_process(app_state: AppState, session_id: int) -> ServerProcess:
    process = app_state.find_process(session_id)
    if process is None:
        raise HTTPException(status_code=HTTP_404_NOT_FOUND, detail=f"No running server with session id {session_id}")
    return process


async def crash_lifecycle(app_state: AppState, process: ServerProcess) -> None:
    await process.wait_for_process_exit()
    if process.get_status() == "crashed":
        app_state.notify_running_changed()


async def _stop_lifecycle(app_state: AppState, process: ServerProcess) -> None:
    await process.wait_for_exit()
    process.set_status("saved")
    app_state.notify_running_changed()
    await asyncio.sleep(4)
    try:
        app_state.processes.remove(process)
    except ValueError:
        pass
    app_state.notify_running_changed()


@get("/api/running", sync_to_thread=False)
def api_running(app_state: AppState) -> list[RunningState]:
    return [p.state() for p in app_state.processes]


@get("/api/running/events")
async def api_running_events(app_state: AppState) -> ServerSentEvent:
    async def gen() -> AsyncGenerator[ServerSentEventMessage, None]:
        queue: asyncio.Queue[None] = asyncio.Queue(maxsize=1)
        app_state.sse_queues.append(queue)
        try:
            yield _running_message(app_state)
            while True:
                try:
                    await asyncio.wait_for(queue.get(), timeout=25)
                    yield _running_message(app_state)
                except TimeoutError:
                    yield ServerSentEventMessage(comment="keepalive")
        finally:
            try:
                app_state.sse_queues.remove(queue)
            except ValueError:
                pass

    return ServerSentEvent(content=gen())


@get("/api/running/{session_id:int}/logs", sync_to_thread=False)
def api_running_logs(app_state: AppState, session_id: int) -> list[str]:
    process = _require_process(app_state, session_id)
    try:
        return read_session_log(process.get_server_name(), session_id)
    except (FileNotFoundError, ValueError):
        return process.get_output()


@get("/api/running/{session_id:int}/stats", sync_to_thread=False)
def api_running_stats(app_state: AppState, session_id: int) -> ServerPerfStats | Response[None]:
    stats = _require_process(app_state, session_id).get_perf_stats()
    if stats is None:
        return Response(content=None, status_code=HTTP_204_NO_CONTENT)
    return stats


@post("/api/running/{session_id:int}/command", status_code=HTTP_204_NO_CONTENT)
async def api_running_command(app_state: AppState, session_id: int, data: CommandRequest) -> None:
    try:
        await _require_process(app_state, session_id).send_command(data.command)
    except RuntimeError as e:
        raise HTTPException(status_code=HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e)) from e


@post("/api/running/{session_id:int}/stop", status_code=HTTP_204_NO_CONTENT)
async def api_running_stop(app_state: AppState, session_id: int) -> None:
    process = _require_process(app_state, session_id)
    await process.request_stop()
    app_state.notify_running_changed()
    asyncio.create_task(_stop_lifecycle(app_state, process))


@post("/api/running/{session_id:int}/dismiss", status_code=HTTP_204_NO_CONTENT)
async def api_running_dismiss(app_state: AppState, session_id: int) -> None:
    process = _require_process(app_state, session_id)
    if process.get_status() != "crashed":
        raise HTTPException(status_code=HTTP_409_CONFLICT, detail=f"Server {session_id} is not crashed")
    app_state.processes.remove(process)
    app_state.notify_running_changed()
