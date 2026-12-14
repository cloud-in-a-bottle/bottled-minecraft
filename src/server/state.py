import asyncio

from server.process import ServerProcess


class AppState:
    def __init__(self) -> None:
        self.processes: list[ServerProcess] = []
        self.sse_queues: list[asyncio.Queue[None]] = []

    def find_process(self, session_id: int) -> ServerProcess | None:
        for p in self.processes:
            if p.get_session_id() == session_id:
                return p
        return None

    def live_process(self, server: str) -> ServerProcess | None:
        """The process for this server that is still running or shutting down, if any."""
        for p in self.processes:
            if p.get_server_name() == server and p.get_status() in ("running", "stopping", "saving"):
                return p
        return None

    def notify_running_changed(self) -> None:
        for q in self.sse_queues:
            if not q.full():
                q.put_nowait(None)
