import asyncio
import os
import time
from collections import deque
from datetime import datetime
from typing import TextIO

import psutil
from loguru import logger

from server.datatypes import RunningState
from server.datatypes import ServerInfo
from server.datatypes import ServerPerfStats
from server.java import ensure_java
from server.java import required_java_version
from server.jvm import heap_flags
from server.mod_loaders import ensure_loader
from server.mod_loaders import get_launch_cmd
from server.properties import write_properties
from server.servers import server_dir
from server.sessions import allocate_session_id
from server.sessions import session_log_path
from server.versions import ensure_version
from server.versions import get_version_string
from server.versions import version_jar_path


class ServerProcess:
    """One running Minecraft server: a server configuration launched on one of its saves."""

    def __init__(self, server: ServerInfo, save: str, jvm_args: list[str]) -> None:
        self._server = server
        self._save = save
        self._jvm_args = jvm_args
        self._session_id: int = allocate_session_id()
        self._process: asyncio.subprocess.Process | None = None
        self._psutil_proc: psutil.Process | None = None
        self._start_time: float | None = None
        self._status: str = "running"
        self._output: deque[str] = deque(maxlen=1000)
        self._log_file: TextIO | None = None
        self._reader_task: asyncio.Task[None] | None = None

    async def run(self) -> None:
        server = self._server
        work_dir = server_dir(server.name).resolve()

        await ensure_version(server.version)
        java_bin = await ensure_java(required_java_version(server.version))

        write_properties(server.name, {"server-port": str(server.port), "level-name": self._save})

        if server.mod_loader == "vanilla":
            jar = version_jar_path(server.version).resolve()
            cmd: list[str] = [
                str(java_bin),
                *heap_flags(server.memory_mb, self._jvm_args),
                *self._jvm_args,
                "-jar",
                str(jar),
                "--nogui",
            ]
            proc_env = None
        else:
            mc_version = get_version_string(server.version)
            await ensure_loader(work_dir, mc_version, server.mod_loader, server.mod_loader_version, java_bin)
            cmd, extra_env = get_launch_cmd(
                work_dir,
                mc_version,
                server.mod_loader,
                server.mod_loader_version,
                server.memory_mb,
                java_bin,
                self._jvm_args,
            )
            proc_env = {**os.environ, **extra_env} if extra_env else None

        self._process = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=work_dir,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=proc_env,
        )
        self._start_time = time.monotonic()
        self._status = "running"
        self._psutil_proc = psutil.Process(self._process.pid)
        self._psutil_proc.cpu_percent()  # initialise CPU baseline
        self._log_file = session_log_path(server.name, self._session_id, datetime.now(), self._save).open(
            "w", encoding="utf-8"
        )
        self._reader_task = asyncio.create_task(self._read_output())

    async def _read_output(self) -> None:
        assert self._process is not None and self._process.stdout is not None
        async for line in self._process.stdout:
            decoded = line.decode(errors="replace").rstrip()
            self._output.append(decoded)
            if self._log_file is not None:
                self._log_file.write(decoded + "\n")
                self._log_file.flush()
        await self._process.wait()
        if self._log_file is not None:
            self._log_file.close()
            self._log_file = None
        if self._status == "running":
            self._status = "crashed"
            if self._process.stdin is not None and not self._process.stdin.is_closing():
                self._process.stdin.close()
                try:
                    await self._process.stdin.wait_closed()
                except Exception:
                    pass
            logger.error(
                "Minecraft server {!r} (save {!r}) exited unexpectedly with code {}",
                self._server.name,
                self._save,
                self._process.returncode,
            )

    async def wait_for_process_exit(self) -> None:
        if self._reader_task is not None:
            try:
                await self._reader_task
            except asyncio.CancelledError:
                pass

    async def request_stop(self) -> None:
        """Send the stop command without waiting for the process to exit."""
        if self._status != "running":
            return
        self._status = "stopping"
        if self._process is not None and self._process.returncode is None and self._process.stdin is not None:
            try:
                self._process.stdin.write(b"stop\n")
                await self._process.stdin.drain()
                self._process.stdin.close()
            except (BrokenPipeError, OSError):
                pass

    async def wait_for_exit(self, timeout: float = 35) -> None:
        """Wait for the process to fully exit after a stop request, killing it after the timeout."""
        if self._process is None:
            return
        try:
            await asyncio.wait_for(self._process.wait(), timeout=timeout)
        except TimeoutError:
            self._process.kill()
            await self._process.wait()
        if self._reader_task is not None and not self._reader_task.done():
            self._reader_task.cancel()
            try:
                await self._reader_task
            except asyncio.CancelledError:
                pass
        if self._log_file is not None:
            self._log_file.close()
            self._log_file = None

    async def stop(self) -> None:
        await self.request_stop()
        await self.wait_for_exit()

    async def send_command(self, command: str) -> None:
        if self._process is None or self._process.returncode is not None:
            raise RuntimeError("Server is not running")
        if self._process.stdin is None:
            raise RuntimeError("Server stdin is not available")
        try:
            self._process.stdin.write(command.encode() + b"\n")
            await self._process.stdin.drain()
        except (BrokenPipeError, OSError) as e:
            raise RuntimeError(f"Failed to send command: {e}") from e
        self._output.append(f"> {command}")

    def get_perf_stats(self) -> ServerPerfStats | None:
        if self._process is None or self._process.returncode is not None:
            return None
        try:
            proc = self._psutil_proc or psutil.Process(self._process.pid)
            return ServerPerfStats(
                pid=self._process.pid,
                cpu_percent=proc.cpu_percent(),
                memory_mb=proc.memory_info().rss / (1024 * 1024),
                uptime_seconds=time.monotonic() - (self._start_time or 0),
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return None

    def is_running(self) -> bool:
        return self._process is not None and self._process.returncode is None

    def state(self) -> RunningState:
        return RunningState(
            session_id=self._session_id,
            server=self._server.name,
            save=self._save,
            version=self._server.version,
            port=self._server.port,
            memory_mb=self._server.memory_mb,
            running=self.is_running(),
            status=self._status,
        )

    def get_status(self) -> str:
        return self._status

    def set_status(self, status: str) -> None:
        self._status = status

    def get_server_name(self) -> str:
        return self._server.name

    def get_session_id(self) -> int:
        return self._session_id

    def get_output(self) -> list[str]:
        return list(self._output)
