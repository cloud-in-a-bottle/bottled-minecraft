import contextlib
import os
import sqlite3
from collections.abc import Iterator
from pathlib import Path

_SERVER_COLUMNS = [
    ("mod_loader", "TEXT NOT NULL DEFAULT 'vanilla'"),
    ("mod_loader_version", "TEXT NOT NULL DEFAULT ''"),
    ("memory_mb", "INTEGER NOT NULL DEFAULT 2048"),
    ("jvm_args", "TEXT NOT NULL DEFAULT ''"),
    ("flags_preset", "TEXT NOT NULL DEFAULT 'none'"),
    ("last_save", "TEXT NOT NULL DEFAULT ''"),
    # Mojang version id. The older integer `version` column is only read to fill this in on startup.
    ("mc_version", "TEXT NOT NULL DEFAULT ''"),
]


def _migrate(conn: sqlite3.Connection) -> None:
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "worlds" in tables and "servers" not in tables:
        # Servers used to be called worlds, before a server could hold several saves.
        conn.execute("ALTER TABLE worlds RENAME TO servers")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS servers (
            name    TEXT PRIMARY KEY,
            port    INTEGER NOT NULL,
            version INTEGER NOT NULL DEFAULT 0
        )
    """)
    existing = {row[1] for row in conn.execute("PRAGMA table_info(servers)")}
    for col, defn in _SERVER_COLUMNS:
        if col not in existing:
            conn.execute(f"ALTER TABLE servers ADD COLUMN {col} {defn}")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS saves (
            server TEXT NOT NULL,
            name   TEXT NOT NULL,
            PRIMARY KEY (server, name)
        )
    """)
    conn.commit()


@contextlib.contextmanager
def db() -> Iterator[sqlite3.Connection]:
    path = Path(os.environ["OPENHOST_SQLITE_DEFAULT"])
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    _migrate(conn)
    try:
        yield conn
    except Exception:
        conn.rollback()
        raise
    else:
        conn.commit()
    finally:
        conn.close()
