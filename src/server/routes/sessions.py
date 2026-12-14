from litestar import get
from litestar.exceptions import HTTPException
from litestar.status_codes import HTTP_404_NOT_FOUND

from server.routes.servers import require_server
from server.sessions import SessionEntry
from server.sessions import list_sessions
from server.sessions import read_session_log


@get("/api/servers/{name:str}/sessions", sync_to_thread=False)
def api_server_sessions(name: str) -> list[SessionEntry]:
    require_server(name)
    return list_sessions(name)


@get("/api/servers/{name:str}/sessions/{session_id:int}/log", sync_to_thread=False)
def api_server_session_log(name: str, session_id: int) -> list[str]:
    require_server(name)
    try:
        return read_session_log(name, session_id)
    except FileNotFoundError as e:
        raise HTTPException(status_code=HTTP_404_NOT_FOUND, detail=str(e)) from e
