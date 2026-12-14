import os
from pathlib import Path

from loguru import logger

from server.db import db
from server.legacy_version_map import LEGACY_VERSION_MAP
from server.saves import DEFAULT_SAVE
from server.servers import server_dir
from server.versions import read_jar_version_name

# Everything Minecraft keeps inside a world (level-name) folder, as opposed to the server directory around it.
_SAVE_ENTRIES = (
    "level.dat",
    "level.dat_old",
    "session.lock",
    "icon.png",
    "region",
    "DIM1",
    "DIM-1",
    "data",
    "playerdata",
    "advancements",
    "stats",
    "poi",
    "entities",
    "datapacks",
    "dimensions",
    "serverconfig",
)


def run_migrations() -> None:
    """Bring app data from older layouts up to date. Safe to run on every startup."""
    migrate_data_layout()
    migrate_version_names()


def migrate_version_names() -> None:
    """Servers used to record Mojang's integer data version; they now record the version id ("1.21.5"). Translate
    old rows through the frozen wiki table, or failing that the JAR an even older layout copied into the server dir."""
    with db() as conn:
        rows = conn.execute("SELECT name, version FROM servers WHERE mc_version = ''").fetchall()
        for name, data_version in rows:
            mc_version = LEGACY_VERSION_MAP.get(int(data_version))
            if mc_version is None:
                for jar in server_dir(str(name)).glob("*.jar"):
                    mc_version = read_jar_version_name(jar)
                    if mc_version:
                        break
            if mc_version is None:
                logger.warning(
                    "Could not work out the Minecraft version of server {!r} (data version {})", name, data_version
                )
                continue
            conn.execute("UPDATE servers SET mc_version = ? WHERE name = ?", (mc_version, name))
            logger.info("Recorded server {!r} as Minecraft {}", name, mc_version)


def migrate_data_layout() -> None:
    data = Path(os.environ["OPENHOST_APP_DATA_DIR"])
    old_root, root = data / "worlds", data / "servers"
    if old_root.is_dir() and not root.exists():
        old_root.rename(root)
        logger.info("Renamed {} to {}", old_root, root)
    if not root.is_dir():
        return
    for d in sorted(root.iterdir()):
        if d.is_dir() and (d / "level.dat").exists():
            _move_root_save(d)


def _move_root_save(server: Path) -> None:
    """Older imports unpacked the world into the server directory itself, where Minecraft never looked for it (it
    loads the level-name subfolder). Move it into a save folder so it shows up and can be started."""
    target = server / DEFAULT_SAVE
    if (target / "level.dat").exists():
        target = server / "imported"
    if (target / "level.dat").exists():
        logger.warning("Server {} has a world at its root but {} already exists; leaving it", server.name, target)
        return
    target.mkdir(exist_ok=True)
    for entry in _SAVE_ENTRIES:
        src = server / entry
        if src.exists():
            src.rename(target / entry)
    logger.info("Moved the world at the root of server {} into save {!r}", server.name, target.name)
