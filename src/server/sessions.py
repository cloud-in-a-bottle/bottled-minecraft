import os
import re
from datetime import datetime
from pathlib import Path

import attr

_FILENAME_RE = re.compile(r"^(\d{6})-(\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2})\.log$")


def _data_dir() -> Path:
    return Path(os.environ["OPENHOST_APP_DATA_DIR"])


def allocate_session_id() -> int:
    """Read, increment, and persist the global session counter. Returns the new ID."""
    path = _data_dir() / "session_counter.txt"
    try:
        current = int(path.read_text().strip())
    except (FileNotFoundError, ValueError):
        current = 0
    next_id = current + 1
    path.write_text(str(next_id))
    return next_id


def _log_dir(server: str) -> Path:
    return _data_dir() / "logs" / server


def session_log_path(server: str, session_id: int, started_at: datetime) -> Path:
    d = _log_dir(server)
    d.mkdir(parents=True, exist_ok=True)
    ts = started_at.strftime("%Y-%m-%dT%H-%M-%S")
    return d / f"{session_id:06d}-{ts}.log"


@attr.s(auto_attribs=True, frozen=True)
class SessionEntry:
    session_id: int
    started_at: str  # e.g. "2025-06-17T14-30-00"


@attr.s(auto_attribs=True, frozen=True)
class ServerSessions:
    server: str
    sessions: list[SessionEntry]


def list_all_sessions() -> list[ServerSessions]:
    logs_dir = _data_dir() / "logs"
    if not logs_dir.exists():
        return []
    result = []
    for d in sorted(logs_dir.iterdir()):
        if not d.is_dir():
            continue
        entries = []
        for f in sorted(d.glob("*.log"), reverse=True):
            m = _FILENAME_RE.match(f.name)
            if m:
                entries.append(SessionEntry(session_id=int(m.group(1)), started_at=m.group(2)))
        if entries:
            result.append(ServerSessions(server=d.name, sessions=entries))
    return result


def read_session_log(server: str, session_id: int) -> list[str]:
    if "/" in server or ".." in server:
        raise ValueError(f"Invalid server name: {server!r}")
    matches = list(_log_dir(server).glob(f"{session_id:06d}-*.log"))
    if not matches:
        raise FileNotFoundError(f"Session {session_id} not found for server {server!r}")
    return matches[0].read_text().splitlines()
