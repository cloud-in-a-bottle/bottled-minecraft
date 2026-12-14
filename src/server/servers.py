import os
import re
import shutil
from pathlib import Path

import attr

from server.datatypes import CreateServerRequest
from server.datatypes import LaunchSettings
from server.datatypes import ServerInfo
from server.db import db
from server.jvm import FLAGS_PRESETS
from server.versions import read_jar_data_version

MINECRAFT_PORTS: tuple[int, ...] = tuple(range(25565, 25570))
_SERVER_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_\- ]*$")
_SELECT = (
    "SELECT name, version, port, mod_loader, mod_loader_version, memory_mb, jvm_args, flags_preset, last_save "
    "FROM servers"
)


def servers_root() -> Path:
    return Path(os.environ["OPENHOST_APP_DATA_DIR"]) / "servers"


def server_dir(name: str) -> Path:
    return servers_root() / name


def validate_server_name(name: str) -> None:
    if not _SERVER_NAME_RE.match(name):
        raise ValueError(
            "Server name must start with a letter or digit and contain only letters, digits, spaces, hyphens, or "
            "underscores"
        )


def assign_port(used_ports: set[int]) -> int:
    for port in MINECRAFT_PORTS:
        if port not in used_ports:
            return port
    raise RuntimeError(f"No Minecraft ports available (pool exhausted: {MINECRAFT_PORTS[0]}-{MINECRAFT_PORTS[-1]})")


def _row_to_info(row: tuple[object, ...]) -> ServerInfo:
    return ServerInfo(
        name=str(row[0]),
        version=int(str(row[1])),
        port=int(str(row[2])),
        mod_loader=str(row[3]),
        mod_loader_version=str(row[4]),
        memory_mb=int(str(row[5])),
        jvm_args=str(row[6]),
        flags_preset=str(row[7]),
        last_save=str(row[8]),
    )


def get_server(name: str) -> ServerInfo | None:
    """The server with this name, or None when its directory or database row is missing."""
    if not server_dir(name).is_dir():
        return None
    with db() as conn:
        row = conn.execute(_SELECT + " WHERE name = ?", (name,)).fetchone()
    if row is None:
        return None
    info = _row_to_info(row)
    if info.version == 0:
        # Rows from before versions were recorded: read it from the JAR that used to be copied into the directory.
        jars = list(server_dir(name).glob("*.jar"))
        if not jars:
            return None
        info = attr.evolve(info, version=read_jar_data_version(jars[0]))
    return info


def require_server(name: str) -> ServerInfo:
    info = get_server(name)
    if info is None:
        raise KeyError(f"No server named {name!r}")
    return info


def list_servers() -> list[ServerInfo]:
    root = servers_root()
    if not root.exists():
        return []
    result = []
    for p in sorted(root.iterdir()):
        if p.is_dir():
            info = get_server(p.name)
            if info is not None:
                result.append(info)
    return result


def create_server(req: CreateServerRequest, port: int) -> None:
    d = server_dir(req.name)
    d.mkdir(parents=True, exist_ok=True)
    (d / "eula.txt").write_text("eula=true\n")
    if req.mod_loader != "vanilla":
        (d / "mods").mkdir(exist_ok=True)
    with db() as conn:
        conn.execute(
            "INSERT INTO servers (name, port, version, mod_loader, mod_loader_version) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET port=excluded.port, version=excluded.version, "
            "mod_loader=excluded.mod_loader, mod_loader_version=excluded.mod_loader_version",
            (req.name, port, req.version, req.mod_loader, req.mod_loader_version),
        )


def update_server_jar(name: str, version: int, mod_loader: str, mod_loader_version: str) -> None:
    with db() as conn:
        cur = conn.execute(
            "UPDATE servers SET version = ?, mod_loader = ?, mod_loader_version = ? WHERE name = ?",
            (version, mod_loader, mod_loader_version, name),
        )
    if cur.rowcount == 0:
        raise KeyError(f"No server named {name!r}")


def get_launch_settings(name: str) -> LaunchSettings:
    with db() as conn:
        row = conn.execute("SELECT memory_mb, jvm_args, flags_preset FROM servers WHERE name = ?", (name,)).fetchone()
    if row is None:
        raise KeyError(f"No server named {name!r}")
    return LaunchSettings(memory_mb=int(row[0]), jvm_args=str(row[1]), flags_preset=str(row[2]))


def save_launch_settings(name: str, settings: LaunchSettings) -> None:
    if settings.flags_preset not in FLAGS_PRESETS:
        raise ValueError(f"Unknown flags preset: {settings.flags_preset!r}")
    if settings.memory_mb <= 0:
        raise ValueError("memory_mb must be positive")
    with db() as conn:
        cur = conn.execute(
            "UPDATE servers SET memory_mb = ?, jvm_args = ?, flags_preset = ? WHERE name = ?",
            (settings.memory_mb, settings.jvm_args, settings.flags_preset, name),
        )
    if cur.rowcount == 0:
        raise KeyError(f"No server named {name!r}")


def set_last_save(name: str, save: str) -> None:
    with db() as conn:
        conn.execute("UPDATE servers SET last_save = ? WHERE name = ?", (save, name))


def delete_server(name: str) -> None:
    with db() as conn:
        conn.execute("DELETE FROM saves WHERE server = ?", (name,))
        conn.execute("DELETE FROM servers WHERE name = ?", (name,))
    d = server_dir(name)
    if d.exists():
        shutil.rmtree(d)
