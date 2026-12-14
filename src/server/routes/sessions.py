from litestar import get
from litestar.exceptions import HTTPException
from litestar.status_codes import HTTP_404_NOT_FOUND

from server.sessions import ServerSessions
from server.sessions import SessionEntry  # noqa: F401 — re-exported for the Litestar schema
from server.sessions import list_all_sessions
from server.sessions import read_session_log


@get("/api/sessions", sync_to_thread=False)
def api_sessions() -> list[ServerSessions]:
    return list_all_sessions()


@get("/api/sessions/log", sync_to_thread=False)
def api_session_log(server: str, session_id: int) -> list[str]:
    try:
        return read_session_log(server, session_id)
    except (FileNotFoundError, ValueError) as e:
        raise HTTPException(status_code=HTTP_404_NOT_FOUND, detail=str(e)) from e
