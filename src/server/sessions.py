import os
import re
from datetime import datetime
from pathlib import Path

import attr

# <session id>-<start time>-<save>.log; logs from before saves were recorded have no save part.
_FILENAME_RE = re.compile(r"^(\d{6})-(\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2})(?:-([A-Za-z0-9_\-]+))?\.log$")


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


def session_log_path(server: str, session_id: int, started_at: datetime, save: str) -> Path:
    d = _log_dir(server)
    d.mkdir(parents=True, exist_ok=True)
    ts = started_at.strftime("%Y-%m-%dT%H-%M-%S")
    return d / f"{session_id:06d}-{ts}-{save}.log"


@attr.s(auto_attribs=True, frozen=True)
class SessionEntry:
    session_id: int
    started_at: str  # e.g. "2025-06-17T14-30-00"
    save: str  # "" for logs written before saves were recorded


def list_sessions(server: str) -> list[SessionEntry]:
    """Past and current sessions of a server, newest first."""
    _check_name(server)
    d = _log_dir(server)
    if not d.is_dir():
        return []
    entries = []
    for f in sorted(d.glob("*.log"), reverse=True):
        m = _FILENAME_RE.match(f.name)
        if m:
            entries.append(SessionEntry(session_id=int(m.group(1)), started_at=m.group(2), save=m.group(3) or ""))
    return entries


def read_session_log(server: str, session_id: int) -> list[str]:
    _check_name(server)
    matches = list(_log_dir(server).glob(f"{session_id:06d}-*.log"))
    if not matches:
        raise FileNotFoundError(f"Session {session_id} not found for server {server!r}")
    return matches[0].read_text().splitlines()


def _check_name(server: str) -> None:
    if "/" in server or ".." in server:
        raise ValueError(f"Invalid server name: {server!r}")
