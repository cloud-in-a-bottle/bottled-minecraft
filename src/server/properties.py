from pathlib import Path

from server.servers import server_dir

# The subset of server.properties exposed in the UI.
CONFIG_KEYS = [
    "motd",
    "max-players",
    "difficulty",
    "gamemode",
    "pvp",
    "spawn-protection",
    "view-distance",
    "simulation-distance",
    "allow-flight",
    "allow-nether",
]

_CONFIG_DEFAULTS: dict[str, str] = {
    "motd": "A Minecraft Server",
    "max-players": "20",
    "difficulty": "easy",
    "gamemode": "survival",
    "pvp": "true",
    "spawn-protection": "16",
    "view-distance": "10",
    "simulation-distance": "10",
    "allow-flight": "false",
    "allow-nether": "true",
}


def properties_path(server: str) -> Path:
    return server_dir(server) / "server.properties"


def read_config(server: str) -> dict[str, str]:
    """The UI-exposed keys of server.properties, with Minecraft's defaults for anything not set."""
    result = dict(_CONFIG_DEFAULTS)
    props = properties_path(server)
    if not props.exists():
        return result
    for line in props.read_text().splitlines():
        line = line.strip()
        if line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        if key in CONFIG_KEYS:
            result[key] = val.strip()
    return result


def write_properties(server: str, updates: dict[str, str]) -> None:
    """Set keys in server.properties, keeping every other line as it is."""
    props = properties_path(server)
    lines = props.read_text().splitlines() if props.exists() else []
    updated: set[str] = set()
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("#") or "=" not in stripped:
            new_lines.append(line)
            continue
        key = stripped.partition("=")[0].strip()
        if key in updates:
            new_lines.append(f"{key}={updates[key]}")
            updated.add(key)
        else:
            new_lines.append(line)
    for key, val in updates.items():
        if key not in updated:
            new_lines.append(f"{key}={val}")
    props.write_text("\n".join(new_lines) + "\n")
