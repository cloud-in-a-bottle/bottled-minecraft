import asyncio

from litestar import delete
from litestar import get
from litestar import post
from litestar.exceptions import HTTPException
from litestar.status_codes import HTTP_201_CREATED
from litestar.status_codes import HTTP_204_NO_CONTENT
from litestar.status_codes import HTTP_400_BAD_REQUEST
from litestar.status_codes import HTTP_404_NOT_FOUND
from litestar.status_codes import HTTP_409_CONFLICT
from litestar.status_codes import HTTP_500_INTERNAL_SERVER_ERROR

from server.datatypes import CreateServerRequest
from server.datatypes import JarUpdate
from server.datatypes import LaunchSettings
from server.datatypes import ServerInfo
from server.datatypes import StartRequest
from server.java import ensure_java
from server.java import required_java_version
from server.jvm import effective_jvm_args
from server.mod_loaders import cleanup_loader_files
from server.mod_loaders import ensure_loader
from server.process import ServerProcess
from server.properties import CONFIG_KEYS
from server.properties import read_config
from server.properties import write_properties
from server.routes.running import crash_lifecycle
from server.saves import DEFAULT_SAVE
from server.saves import create_save
from server.saves import list_saves
from server.servers import MINECRAFT_PORTS
from server.servers import assign_port
from server.servers import create_server
from server.servers import delete_server
from server.servers import get_launch_settings
from server.servers import get_server
from server.servers import list_servers
from server.servers import save_launch_settings
from server.servers import server_dir
from server.servers import set_last_save
from server.servers import update_server_jar
from server.servers import validate_server_name
from server.state import AppState
from server.versions import ensure_version
from server.versions import get_version_string
from server.versions import read_jar_data_version
from server.versions import version_jar_path


def require_server(name: str) -> ServerInfo:
    info = get_server(name)
    if info is None:
        raise HTTPException(status_code=HTTP_404_NOT_FOUND, detail=f"Server '{name}' not found")
    return info


def require_stopped(app_state: AppState, name: str) -> None:
    if app_state.live_process(name) is not None:
        raise HTTPException(status_code=HTTP_409_CONFLICT, detail=f"Server '{name}' is running")


@get("/api/servers", sync_to_thread=False)
def api_servers() -> list[ServerInfo]:
    return list_servers()


@post("/api/servers", status_code=HTTP_201_CREATED)
async def api_create_server(data: CreateServerRequest) -> None:
    try:
        validate_server_name(data.name)
    except ValueError as e:
        raise HTTPException(status_code=HTTP_400_BAD_REQUEST, detail=str(e)) from e
    if get_server(data.name) is not None:
        raise HTTPException(status_code=HTTP_409_CONFLICT, detail=f"Server '{data.name}' already exists")
    try:
        await ensure_version(data.version)
        dv = read_jar_data_version(version_jar_path(data.version))
        java_bin = await ensure_java(required_java_version(dv))
    except (RuntimeError, ValueError) as e:
        raise HTTPException(status_code=HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e)) from e
    used_ports = {s.port for s in list_servers()}
    if data.port != 0:
        if data.port not in MINECRAFT_PORTS or data.port in used_ports:
            raise HTTPException(status_code=HTTP_400_BAD_REQUEST, detail=f"Port {data.port} is not available")
        port = data.port
    else:
        try:
            port = assign_port(used_ports)
        except RuntimeError as e:
            raise HTTPException(status_code=HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e)) from e
    create_server(data, port)
    create_save(data.name, DEFAULT_SAVE)
    if data.mod_loader != "vanilla":
        mc_version = get_version_string(data.version)
        try:
            await ensure_loader(server_dir(data.name), mc_version, data.mod_loader, data.mod_loader_version, java_bin)
        except (RuntimeError, ValueError) as e:
            delete_server(data.name)
            raise HTTPException(status_code=HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e)) from e


@delete("/api/servers/{name:str}", status_code=HTTP_204_NO_CONTENT)
async def api_delete_server(name: str, app_state: AppState) -> None:
    require_server(name)
    require_stopped(app_state, name)
    delete_server(name)


@post("/api/servers/{name:str}/start")
async def api_start(name: str, data: StartRequest, app_state: AppState) -> int:
    """Launch a server on one of its saves. Returns the session id."""
    server = require_server(name)
    require_stopped(app_state, name)
    if data.save not in {s.name for s in list_saves(name)}:
        raise HTTPException(status_code=HTTP_404_NOT_FOUND, detail=f"Save '{data.save}' not found")
    try:
        jvm_args = effective_jvm_args(server.memory_mb, server.jvm_args, server.flags_preset)
        process = ServerProcess(server, data.save, jvm_args)
    except Exception as e:
        raise HTTPException(status_code=HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Could not start '{name}': {e}") from e
    app_state.processes.append(process)
    try:
        await process.run()
    except Exception as e:
        app_state.processes.remove(process)
        raise HTTPException(status_code=HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e)) from e
    set_last_save(name, data.save)
    app_state.notify_running_changed()
    asyncio.create_task(crash_lifecycle(app_state, process))
    return process.get_session_id()


@get("/api/servers/{name:str}/launch-settings", sync_to_thread=False)
def api_get_launch_settings(name: str) -> LaunchSettings:
    require_server(name)
    return get_launch_settings(name)


@post("/api/servers/{name:str}/launch-settings", status_code=HTTP_204_NO_CONTENT)
async def api_save_launch_settings(name: str, data: LaunchSettings) -> None:
    require_server(name)
    try:
        save_launch_settings(name, data)
    except ValueError as e:
        raise HTTPException(status_code=HTTP_400_BAD_REQUEST, detail=str(e)) from e


@get("/api/servers/{name:str}/config", sync_to_thread=False)
def api_server_config(name: str) -> dict[str, str]:
    require_server(name)
    return read_config(name)


@post("/api/servers/{name:str}/config", status_code=HTTP_204_NO_CONTENT)
async def api_update_server_config(name: str, data: dict[str, str]) -> None:
    require_server(name)
    unknown = set(data) - set(CONFIG_KEYS)
    if unknown:
        raise HTTPException(status_code=HTTP_400_BAD_REQUEST, detail=f"Unknown settings: {sorted(unknown)}")
    try:
        write_properties(name, data)
    except OSError as e:
        raise HTTPException(status_code=HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e)) from e


@post("/api/servers/{name:str}/jar", status_code=HTTP_204_NO_CONTENT)
async def api_update_server_jar(name: str, data: JarUpdate, app_state: AppState) -> None:
    server = require_server(name)
    require_stopped(app_state, name)
    try:
        await ensure_version(data.version)
        dv = read_jar_data_version(version_jar_path(data.version))
        java_bin = await ensure_java(required_java_version(dv))
    except (RuntimeError, ValueError) as e:
        raise HTTPException(status_code=HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e)) from e
    d = server_dir(name)
    version_changed = data.version != server.version
    loader_changed = data.mod_loader != server.mod_loader or data.mod_loader_version != server.mod_loader_version
    if (version_changed or loader_changed) and server.mod_loader != "vanilla":
        cleanup_loader_files(d, server.mod_loader)
    if data.mod_loader != "vanilla":
        mc_version = get_version_string(data.version)
        try:
            await ensure_loader(d, mc_version, data.mod_loader, data.mod_loader_version, java_bin)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(status_code=HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e)) from e
        (d / "mods").mkdir(exist_ok=True)
    update_server_jar(name, data.version, data.mod_loader, data.mod_loader_version)
