import os
from pathlib import Path

from loguru import logger

from server.saves import DEFAULT_SAVE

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


def migrate_data_layout() -> None:
    """Bring app data from older layouts up to date. Safe to run on every startup."""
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
