from typing import Any
from typing import cast

import attr
from litestar import Litestar
from litestar import Request
from litestar import get
from litestar.datastructures import State
from litestar.di import Provide
from litestar.enums import ScopeType
from litestar.exceptions import HTTPException
from litestar.response import Response
from litestar.status_codes import HTTP_500_INTERNAL_SERVER_ERROR
from litestar.types import ASGIApp
from litestar.types import Message
from litestar.types import Receive
from litestar.types import Scope
from litestar.types import Send
from loguru import logger

from server.migrate import migrate_data_layout
from server.routes.pages import app_js
from server.routes.pages import index
from server.routes.running import api_running
from server.routes.running import api_running_command
from server.routes.running import api_running_dismiss
from server.routes.running import api_running_events
from server.routes.running import api_running_logs
from server.routes.running import api_running_stats
from server.routes.running import api_running_stop
from server.routes.saves import api_create_save
from server.routes.saves import api_delete_save
from server.routes.saves import api_import_save
from server.routes.saves import api_list_saves
from server.routes.servers import api_create_server
from server.routes.servers import api_delete_server
from server.routes.servers import api_get_launch_settings
from server.routes.servers import api_save_launch_settings
from server.routes.servers import api_server_config
from server.routes.servers import api_servers
from server.routes.servers import api_start
from server.routes.servers import api_update_server_config
from server.routes.servers import api_update_server_jar
from server.routes.sessions import api_session_log
from server.routes.sessions import api_sessions
from server.routes.versions import api_downloaded_versions
from server.routes.versions import api_java_downloaded
from server.routes.versions import api_java_required
from server.routes.versions import api_modloader_versions
from server.routes.versions import api_versions
from server.routes.versions import api_versions_map
from server.state import AppState


def provide_app_state(state: State) -> AppState:
    return cast(AppState, state.app)


async def startup(app: Litestar) -> None:
    migrate_data_layout()
    app.state.app = AppState()


async def shutdown(app: Litestar) -> None:
    if not hasattr(app.state, "app"):
        return
    app_state = cast(AppState, app.state.app)
    for p in app_state.processes:
        if p.is_running():
            await p.stop()


@attr.s(auto_attribs=True, frozen=True)
class HealthStatus:
    status: str


@get("/health", sync_to_thread=False)
def health() -> HealthStatus:
    return HealthStatus(status="ok")


class _AccessLog:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != ScopeType.HTTP:
            await self.app(scope, receive, send)
            return

        status: int = 0

        async def _capture(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        await self.app(scope, receive, _capture)
        logger.info("{} {} {}", scope["method"], scope["path"], status)


def _unhandled_exception_handler(request: Request[Any, Any, Any], exc: Exception) -> Response[dict[str, str]]:
    if isinstance(exc, HTTPException):
        return Response({"detail": exc.detail}, status_code=exc.status_code)
    logger.exception("Unhandled exception on {} {}", request.method, request.url)
    detail = str(exc) or type(exc).__name__
    return Response({"detail": detail}, status_code=HTTP_500_INTERNAL_SERVER_ERROR)


app = Litestar(
    route_handlers=[
        health,
        index,
        app_js,
        api_versions,
        api_versions_map,
        api_downloaded_versions,
        api_modloader_versions,
        api_java_downloaded,
        api_java_required,
        api_servers,
        api_create_server,
        api_delete_server,
        api_start,
        api_get_launch_settings,
        api_save_launch_settings,
        api_server_config,
        api_update_server_config,
        api_update_server_jar,
        api_list_saves,
        api_create_save,
        api_import_save,
        api_delete_save,
        api_running,
        api_running_events,
        api_running_logs,
        api_running_stats,
        api_running_command,
        api_running_stop,
        api_running_dismiss,
        api_sessions,
        api_session_log,
    ],
    middleware=[_AccessLog],
    dependencies={"app_state": Provide(provide_app_state, sync_to_thread=False)},
    on_startup=[startup],
    on_shutdown=[shutdown],
    exception_handlers={Exception: _unhandled_exception_handler},
)
