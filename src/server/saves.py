import os
import re
import shutil
import zipfile
from pathlib import Path

from server.datatypes import SaveInfo
from server.db import db
from server.servers import server_dir

DEFAULT_SAVE = "world"
# No spaces: the name goes into server.properties as level-name and becomes a directory name.
_SAVE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{0,63}$")


def validate_save_name(name: str) -> None:
    if not _SAVE_NAME_RE.match(name):
        raise ValueError(
            "Save name must start with a letter or digit and contain only letters, digits, hyphens, or underscores"
        )


def save_dir(server: str, save: str) -> Path:
    validate_save_name(save)
    return server_dir(server) / save


def _registered(server: str) -> set[str]:
    with db() as conn:
        return {str(row[0]) for row in conn.execute("SELECT name FROM saves WHERE server = ?", (server,))}


def _register(server: str, names: list[str]) -> None:
    with db() as conn:
        conn.executemany("INSERT OR IGNORE INTO saves (server, name) VALUES (?, ?)", [(server, n) for n in names])


def list_saves(server: str) -> list[SaveInfo]:
    """Registered saves plus any directory holding a level.dat, which is registered on sight so pre-existing and
    hand-copied worlds show up."""
    registered = _registered(server)
    d = server_dir(server)
    on_disk: set[str] = set()
    if d.is_dir():
        for p in d.iterdir():
            if p.is_dir() and (p / "level.dat").exists() and _SAVE_NAME_RE.match(p.name):
                on_disk.add(p.name)
    discovered = sorted(on_disk - registered)
    if discovered:
        _register(server, discovered)
    return [SaveInfo(name=n, generated=n in on_disk) for n in sorted(registered | on_disk)]


def create_save(server: str, name: str) -> None:
    d = save_dir(server, name)
    if d.exists() or name in _registered(server):
        raise ValueError(f"Save {name!r} already exists")
    d.mkdir(parents=True)
    _register(server, [name])


def import_save(server: str, name: str, zip_bytes: bytes) -> None:
    dest = save_dir(server, name)
    if dest.exists() or name in _registered(server):
        raise ValueError(f"Save {name!r} already exists")
    temp_zip = Path(os.environ["OPENHOST_APP_TEMP_DIR"]) / f"import_{server}_{name}.zip"
    dest.mkdir(parents=True)
    try:
        temp_zip.write_bytes(zip_bytes)
        _extract_save_zip(temp_zip, dest)
        if not (dest / "level.dat").exists():
            raise ValueError("Zip does not appear to contain a Minecraft world (no level.dat found)")
        _register(server, [name])
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    finally:
        temp_zip.unlink(missing_ok=True)


def delete_save(server: str, name: str) -> None:
    d = save_dir(server, name)
    registered = name in _registered(server)
    if not d.exists() and not registered:
        raise KeyError(f"No save named {name!r}")
    if d.exists():
        shutil.rmtree(d)
    with db() as conn:
        conn.execute("DELETE FROM saves WHERE server = ? AND name = ?", (server, name))


def _extract_save_zip(zip_path: Path, dest: Path) -> None:
    """Extract a world zip, stripping a single top-level folder if the zip has one, and refusing unsafe paths."""
    dest_str = str(dest.resolve()) + os.sep
    try:
        with zipfile.ZipFile(zip_path) as zf:
            members = zf.namelist()
            roots = {m.split("/")[0] for m in members if m.strip("/")}
            strip_prefix = (next(iter(roots)) + "/") if len(roots) == 1 else ""
            for member in members:
                rel = member[len(strip_prefix) :] if strip_prefix and member.startswith(strip_prefix) else member
                if not rel or rel.endswith("/"):
                    continue
                target = (dest / rel).resolve()
                if not str(target).startswith(dest_str):
                    raise ValueError(f"Zip contains unsafe path: {member!r}")
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as src, target.open("wb") as f:
                    shutil.copyfileobj(src, f)
    except zipfile.BadZipFile as e:
        raise ValueError(f"Invalid zip file: {e}") from e
