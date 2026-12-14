import asyncio
import concurrent.futures
import hashlib
import io
import sqlite3
import zipfile as _zipfile
from collections.abc import AsyncGenerator
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from server.datatypes import CreateServerRequest
from server.datatypes import LaunchSettings
from server.datatypes import ServerInfo
from server.datatypes import VersionMeta
from server.jvm import aikar_flags
from server.jvm import effective_jvm_args
from server.jvm import heap_flags
from server.migrate import migrate_data_layout
from server.migrate import migrate_version_names
from server.mod_loaders import cleanup_loader_files
from server.process import ServerProcess
from server.properties import read_config
from server.properties import write_properties
from server.saves import create_save
from server.saves import delete_save
from server.saves import import_save
from server.saves import list_saves
from server.servers import create_server
from server.servers import delete_server
from server.servers import get_launch_settings
from server.servers import get_server
from server.servers import list_servers
from server.servers import save_launch_settings
from server.servers import set_last_save
from server.servers import update_server_jar
from server.sessions import list_sessions
from server.sessions import read_session_log
from server.sessions import session_log_path
from server.versions import cached_version_meta
from server.versions import download_version
from server.versions import ensure_version
from server.versions import fetch_available_versions
from server.versions import fetch_version_meta
from server.versions import version_jar_path


def _run(coro: Any) -> Any:
    """Run a coroutine in a fresh thread that has no existing event loop."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


_SERVER = ServerInfo(name="test", version="1.21.5", port=25565, memory_mb=2048)


class TestServerProcess:
    def test_initially_not_running(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("server.process.allocate_session_id", lambda: 0)
        assert not ServerProcess(_SERVER, "world", []).is_running()

    def test_state_reports_server_and_save(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("server.process.allocate_session_id", lambda: 7)
        state = ServerProcess(_SERVER, "creative", []).state()
        assert state.session_id == 7
        assert state.server == "test"
        assert state.save == "creative"
        assert state.version == "1.21.5"
        assert state.port == 25565
        assert state.memory_mb == 2048
        assert state.status == "running" and not state.running


# ── httpx mock helpers ────────────────────────────────────────────────────────


class _JsonResponse:
    def __init__(self, data: Any) -> None:
        self._data = data

    def raise_for_status(self) -> "_JsonResponse":
        return self

    def json(self) -> Any:
        return self._data


class _StreamCtx:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def __aenter__(self) -> "_StreamCtx":
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    def raise_for_status(self) -> None:
        pass

    async def aiter_bytes(self, chunk_size: int) -> AsyncGenerator[bytes, None]:
        for chunk in self._chunks:
            yield chunk


class _SequentialClient:
    """Minimal async httpx.AsyncClient stand-in: iterates responses for .get(), streams chunks."""

    def __init__(self, get_responses: list[Any], stream_chunks: list[bytes] | None = None) -> None:
        self._iter = iter(get_responses)
        self._stream_chunks = stream_chunks or []

    async def __aenter__(self) -> "_SequentialClient":
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    async def get(self, url: str, *, timeout: float) -> Any:
        resp = next(self._iter)
        if isinstance(resp, BaseException):
            raise resp
        return resp

    def stream(self, method: str, url: str, *, timeout: float) -> _StreamCtx:
        return _StreamCtx(self._stream_chunks)


_MANIFEST = {"versions": [{"id": "1.21.5", "type": "release", "url": "http://meta.example/1.21.5.json"}]}
_JAR_BYTES = b"fake-jar-content"
_JAR_SHA1 = hashlib.sha1(_JAR_BYTES).hexdigest()
_META = {
    "downloads": {"server": {"url": "http://files.example/server.jar", "sha1": _JAR_SHA1}},
    "javaVersion": {"component": "java-runtime-delta", "majorVersion": 21},
}
_EXPECTED_META = VersionMeta(
    name="1.21.5", jar_url="http://files.example/server.jar", jar_sha1=_JAR_SHA1, java_version=21
)


# ── tests ─────────────────────────────────────────────────────────────────────


class TestFetchAvailableVersions:
    def test_returns_only_release_versions(self, monkeypatch: pytest.MonkeyPatch) -> None:
        manifest = {
            "versions": [
                {"id": "1.21.5", "type": "release"},
                {"id": "1.21.5-rc1", "type": "snapshot"},
                {"id": "1.21.4", "type": "release"},
            ]
        }
        monkeypatch.setattr(httpx, "AsyncClient", lambda: _SequentialClient([_JsonResponse(manifest)]))
        assert _run(fetch_available_versions()) == ["1.21.5", "1.21.4"]

    def test_timeout_raises_runtime_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(httpx, "AsyncClient", lambda: _SequentialClient([httpx.TimeoutException("")]))
        with pytest.raises(RuntimeError, match="Timed out"):
            _run(fetch_available_versions())

    def test_http_error_raises_runtime_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        exc = httpx.HTTPStatusError("", request=httpx.Request("GET", "http://x"), response=httpx.Response(503))
        monkeypatch.setattr(httpx, "AsyncClient", lambda: _SequentialClient([exc]))
        with pytest.raises(RuntimeError, match="HTTP 503"):
            _run(fetch_available_versions())

    def test_request_error_raises_runtime_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(httpx, "AsyncClient", lambda: _SequentialClient([httpx.ConnectError("")]))
        with pytest.raises(RuntimeError, match="Network error"):
            _run(fetch_available_versions())


class TestFetchVersionMeta:
    def test_reads_jar_and_java_version(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            httpx, "AsyncClient", lambda: _SequentialClient([_JsonResponse(_MANIFEST), _JsonResponse(_META)])
        )
        assert _run(fetch_version_meta("1.21.5")) == _EXPECTED_META

    def test_defaults_to_java_8_when_unspecified(self, monkeypatch: pytest.MonkeyPatch) -> None:
        meta = {"downloads": {"server": {"url": "http://x/server.jar", "sha1": "abc"}}}
        monkeypatch.setattr(
            httpx, "AsyncClient", lambda: _SequentialClient([_JsonResponse(_MANIFEST), _JsonResponse(meta)])
        )
        assert _run(fetch_version_meta("1.21.5")).java_version == 8

    def test_unknown_version_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        manifest = {"versions": [{"id": "1.20.0", "type": "release", "url": "http://x"}]}
        monkeypatch.setattr(httpx, "AsyncClient", lambda: _SequentialClient([_JsonResponse(manifest)]))
        with pytest.raises(RuntimeError, match="Unknown Minecraft version: 1.21.5"):
            _run(fetch_version_meta("1.21.5"))

    def test_version_without_server_jar_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            httpx,
            "AsyncClient",
            lambda: _SequentialClient([_JsonResponse(_MANIFEST), _JsonResponse({"downloads": {}})]),
        )
        with pytest.raises(RuntimeError, match="no server download"):
            _run(fetch_version_meta("1.21.5"))

    def test_timeout_raises_runtime_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(httpx, "AsyncClient", lambda: _SequentialClient([httpx.TimeoutException("")]))
        with pytest.raises(RuntimeError, match="Timed out"):
            _run(fetch_version_meta("1.21.5"))


class TestDownloadVersion:
    def test_success_writes_jar_and_meta(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("OPENHOST_APP_TEMP_DIR", str(tmp_path))
        client = _SequentialClient([_JsonResponse(_MANIFEST), _JsonResponse(_META)], stream_chunks=[_JAR_BYTES])
        monkeypatch.setattr(httpx, "AsyncClient", lambda: client)
        assert _run(download_version("1.21.5")) == _EXPECTED_META
        assert version_jar_path("1.21.5").read_bytes() == _JAR_BYTES
        assert cached_version_meta("1.21.5") == _EXPECTED_META

    def test_sha1_mismatch_raises_and_cleans_up(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("OPENHOST_APP_TEMP_DIR", str(tmp_path))
        bad_meta = {"downloads": {"server": {"url": "http://files.example/server.jar", "sha1": "deadbeef" * 5}}}
        client = _SequentialClient([_JsonResponse(_MANIFEST), _JsonResponse(bad_meta)], stream_chunks=[_JAR_BYTES])
        monkeypatch.setattr(httpx, "AsyncClient", lambda: client)
        with pytest.raises(RuntimeError, match="SHA1 mismatch"):
            _run(download_version("1.21.5"))
        assert not version_jar_path("1.21.5").exists()
        assert cached_version_meta("1.21.5") is None

    def test_http_error_raises_runtime_error(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("OPENHOST_APP_TEMP_DIR", str(tmp_path))
        exc = httpx.HTTPStatusError("", request=httpx.Request("GET", "http://x"), response=httpx.Response(404))
        monkeypatch.setattr(httpx, "AsyncClient", lambda: _SequentialClient([exc]))
        with pytest.raises(RuntimeError, match="HTTP 404"):
            _run(download_version("1.21.5"))

    def test_request_error_raises_runtime_error(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("OPENHOST_APP_TEMP_DIR", str(tmp_path))
        monkeypatch.setattr(httpx, "AsyncClient", lambda: _SequentialClient([httpx.ConnectError("")]))
        with pytest.raises(RuntimeError, match="Network error"):
            _run(download_version("1.21.5"))


class TestEnsureVersion:
    def test_uses_cache_when_jar_and_meta_exist(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("OPENHOST_APP_TEMP_DIR", str(tmp_path))
        client = _SequentialClient([_JsonResponse(_MANIFEST), _JsonResponse(_META)], stream_chunks=[_JAR_BYTES])
        monkeypatch.setattr(httpx, "AsyncClient", lambda: client)
        _run(download_version("1.21.5"))

        def _boom() -> None:
            raise AssertionError("network used despite cache")

        monkeypatch.setattr(httpx, "AsyncClient", _boom)
        assert _run(ensure_version("1.21.5")) == _EXPECTED_META

    def test_downloads_when_jar_missing(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("OPENHOST_APP_TEMP_DIR", str(tmp_path))
        called: list[str] = []

        async def _fake_download(v: str) -> VersionMeta:
            called.append(v)
            return _EXPECTED_META

        monkeypatch.setattr("server.versions.download_version", _fake_download)
        assert _run(ensure_version("1.21.5")) == _EXPECTED_META
        assert called == ["1.21.5"]


def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OPENHOST_APP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OPENHOST_APP_TEMP_DIR", str(tmp_path / "tmp"))
    monkeypatch.setenv("OPENHOST_SQLITE_DEFAULT", str(tmp_path / "db.sqlite3"))
    (tmp_path / "tmp").mkdir()


def _make_zip(files: dict[str, bytes], prefix: str = "") -> bytes:
    buf = io.BytesIO()
    with _zipfile.ZipFile(buf, "w") as zf:
        for path, content in files.items():
            zf.writestr(f"{prefix}{path}" if prefix else path, content)
    return buf.getvalue()


class TestServers:
    def test_create_get_list_delete(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        _env(monkeypatch, tmp_path)
        create_server(CreateServerRequest(name="beta", version="1.21.5"), 25566)
        create_server(
            CreateServerRequest(name="alpha", version="1.21.5", mod_loader="fabric", mod_loader_version="0.16"), 25565
        )
        assert (tmp_path / "servers" / "alpha" / "eula.txt").read_text() == "eula=true\n"
        assert (tmp_path / "servers" / "alpha" / "mods").is_dir()
        assert not (tmp_path / "servers" / "beta" / "mods").exists()
        assert [s.name for s in list_servers()] == ["alpha", "beta"]
        assert get_server("alpha") == ServerInfo(
            name="alpha", version="1.21.5", port=25565, mod_loader="fabric", mod_loader_version="0.16"
        )
        assert get_server("nope") is None
        delete_server("alpha")
        assert get_server("alpha") is None
        assert not (tmp_path / "servers" / "alpha").exists()

    def test_update_jar(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        _env(monkeypatch, tmp_path)
        create_server(CreateServerRequest(name="s", version="1.21.5"), 25565)
        update_server_jar("s", "1.21.4", "forge", "52.0.1")
        s = get_server("s")
        assert s is not None and (s.version, s.mod_loader, s.mod_loader_version) == ("1.21.4", "forge", "52.0.1")
        with pytest.raises(KeyError):
            update_server_jar("nope", "1.21.4", "vanilla", "")

    def test_launch_settings_default_roundtrip_and_validation(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        _env(monkeypatch, tmp_path)
        create_server(CreateServerRequest(name="s", version="1.21.5"), 25565)
        assert get_launch_settings("s") == LaunchSettings(memory_mb=2048, jvm_args="", flags_preset="none")
        settings = LaunchSettings(memory_mb=4096, jvm_args="-XX:+UseZGC", flags_preset="custom")
        save_launch_settings("s", settings)
        assert get_launch_settings("s") == settings
        server = get_server("s")
        assert server is not None and server.memory_mb == 4096 and server.flags_preset == "custom"
        with pytest.raises(ValueError, match="Unknown flags preset"):
            save_launch_settings("s", LaunchSettings(flags_preset="bogus"))
        with pytest.raises(ValueError, match="positive"):
            save_launch_settings("s", LaunchSettings(memory_mb=0))
        with pytest.raises(KeyError):
            get_launch_settings("nope")

    def test_last_save(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        _env(monkeypatch, tmp_path)
        create_server(CreateServerRequest(name="s", version="1.21.5"), 25565)
        set_last_save("s", "creative")
        server = get_server("s")
        assert server is not None and server.last_save == "creative"

    def test_worlds_table_is_renamed_and_old_versions_translated(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        _env(monkeypatch, tmp_path)
        conn = sqlite3.connect(str(tmp_path / "db.sqlite3"))
        conn.execute("CREATE TABLE worlds (name TEXT PRIMARY KEY, port INTEGER NOT NULL, version INTEGER NOT NULL)")
        conn.execute("INSERT INTO worlds VALUES ('old', 25565, 4325)")
        conn.execute("INSERT INTO worlds VALUES ('mystery', 25566, 1)")
        conn.commit()
        conn.close()
        (tmp_path / "servers" / "old").mkdir(parents=True)
        (tmp_path / "servers" / "mystery").mkdir(parents=True)
        assert get_server("old") is None  # version not yet translated
        migrate_version_names()
        assert get_server("old") == ServerInfo(name="old", version="1.21.5", port=25565)
        assert get_server("mystery") is None  # unknown data version and no JAR to read it from
        assert [s.name for s in list_servers()] == ["old"]

    def test_version_read_from_jar_left_in_server_dir(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        _env(monkeypatch, tmp_path)
        conn = sqlite3.connect(str(tmp_path / "db.sqlite3"))
        conn.execute("CREATE TABLE worlds (name TEXT PRIMARY KEY, port INTEGER NOT NULL, version INTEGER NOT NULL)")
        conn.execute("INSERT INTO worlds VALUES ('old', 25565, 0)")
        conn.commit()
        conn.close()
        d = tmp_path / "servers" / "old"
        d.mkdir(parents=True)
        with _zipfile.ZipFile(d / "server.jar", "w") as zf:
            zf.writestr("version.json", '{"id": "1.20.1", "world_version": 3465}')
        migrate_version_names()
        assert get_server("old") == ServerInfo(name="old", version="1.20.1", port=25565)


class TestSaves:
    def _server(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
        _env(monkeypatch, tmp_path)
        create_server(CreateServerRequest(name="s", version="1.21.5"), 25565)
        return tmp_path / "servers" / "s"

    def test_create_lists_as_not_generated(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        d = self._server(monkeypatch, tmp_path)
        create_save("s", "world")
        assert (d / "world").is_dir()
        assert [(x.name, x.generated) for x in list_saves("s")] == [("world", False)]
        (d / "world" / "level.dat").write_bytes(b"nbt")
        assert [(x.name, x.generated) for x in list_saves("s")] == [("world", True)]

    def test_discovers_folders_with_level_dat_only(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        d = self._server(monkeypatch, tmp_path)
        (d / "world").mkdir()
        (d / "world" / "level.dat").write_bytes(b"nbt")
        (d / "mods").mkdir(exist_ok=True)
        (d / "logs").mkdir()
        assert [x.name for x in list_saves("s")] == ["world"]

    def test_rejects_bad_names_and_duplicates(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self._server(monkeypatch, tmp_path)
        for bad in ("", "../x", "a/b", "has space", ".hidden", "-dash"):
            with pytest.raises(ValueError):
                create_save("s", bad)
        create_save("s", "world")
        with pytest.raises(ValueError, match="already exists"):
            create_save("s", "world")

    def test_delete(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        d = self._server(monkeypatch, tmp_path)
        create_save("s", "world")
        (d / "world" / "level.dat").write_bytes(b"nbt")
        delete_save("s", "world")
        assert not (d / "world").exists()
        assert list_saves("s") == []
        with pytest.raises(KeyError):
            delete_save("s", "world")

    def test_delete_refuses_traversal(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self._server(monkeypatch, tmp_path)
        create_server(CreateServerRequest(name="other", version="1.21.5"), 25566)
        create_save("other", "world")
        (tmp_path / "servers" / "other" / "world" / "level.dat").write_bytes(b"nbt")
        with pytest.raises(ValueError):
            delete_save("s", "../other/world")
        assert (tmp_path / "servers" / "other" / "world" / "level.dat").exists()

    def test_import_flat_zip(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        d = self._server(monkeypatch, tmp_path)
        import_save("s", "imported", _make_zip({"level.dat": b"nbt", "region/r.0.0.mca": b"chunk"}))
        assert (d / "imported" / "level.dat").read_bytes() == b"nbt"
        assert (d / "imported" / "region" / "r.0.0.mca").read_bytes() == b"chunk"
        assert [(x.name, x.generated) for x in list_saves("s")] == [("imported", True)]

    def test_import_strips_single_top_level_folder(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        d = self._server(monkeypatch, tmp_path)
        import_save("s", "imported", _make_zip({"level.dat": b"nbt"}, prefix="myworld/"))
        assert (d / "imported" / "level.dat").exists()

    def test_import_requires_level_dat_and_cleans_up(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        d = self._server(monkeypatch, tmp_path)
        with pytest.raises(ValueError, match="level.dat"):
            import_save("s", "imported", _make_zip({"server.properties": b"x"}))
        assert not (d / "imported").exists()
        assert list_saves("s") == []

    def test_import_rejects_bad_zip_and_traversal(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        d = self._server(monkeypatch, tmp_path)
        with pytest.raises(ValueError, match="Invalid zip"):
            import_save("s", "imported", b"not a zip")
        buf = io.BytesIO()
        with _zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("level.dat", b"nbt")
            zf.writestr("../sibling.txt", b"pwned")
        with pytest.raises(ValueError, match="unsafe path"):
            import_save("s", "imported", buf.getvalue())
        assert not (d / "imported").exists()
        assert not (d / "sibling.txt").exists()


class TestProperties:
    def test_defaults_when_missing(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        _env(monkeypatch, tmp_path)
        (tmp_path / "servers" / "s").mkdir(parents=True)
        assert read_config("s")["difficulty"] == "easy"

    def test_write_preserves_other_lines(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        _env(monkeypatch, tmp_path)
        d = tmp_path / "servers" / "s"
        d.mkdir(parents=True)
        (d / "server.properties").write_text("#comment\nmotd=hi\nonline-mode=false\n")
        write_properties("s", {"motd": "hello", "level-name": "creative", "server-port": "25566"})
        assert (d / "server.properties").read_text() == (
            "#comment\nmotd=hello\nonline-mode=false\nlevel-name=creative\nserver-port=25566\n"
        )
        assert read_config("s")["motd"] == "hello"


class TestMigrateDataLayout:
    def test_renames_worlds_dir(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        _env(monkeypatch, tmp_path)
        (tmp_path / "worlds" / "s" / "world").mkdir(parents=True)
        migrate_data_layout()
        assert (tmp_path / "servers" / "s" / "world").is_dir()
        assert not (tmp_path / "worlds").exists()

    def test_moves_root_world_into_default_save(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        _env(monkeypatch, tmp_path)
        d = tmp_path / "servers" / "s"
        (d / "region").mkdir(parents=True)
        (d / "level.dat").write_bytes(b"nbt")
        (d / "region" / "r.0.0.mca").write_bytes(b"chunk")
        (d / "server.properties").write_text("motd=x\n")
        (d / "mods").mkdir()
        migrate_data_layout()
        assert (d / "world" / "level.dat").exists()
        assert (d / "world" / "region" / "r.0.0.mca").exists()
        assert (d / "server.properties").exists() and (d / "mods").is_dir()
        assert not (d / "level.dat").exists()

    def test_uses_imported_when_world_is_taken(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        _env(monkeypatch, tmp_path)
        d = tmp_path / "servers" / "s"
        (d / "world").mkdir(parents=True)
        (d / "world" / "level.dat").write_bytes(b"generated")
        (d / "level.dat").write_bytes(b"imported")
        migrate_data_layout()
        assert (d / "world" / "level.dat").read_bytes() == b"generated"
        assert (d / "imported" / "level.dat").read_bytes() == b"imported"

    def test_noop_without_data(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        _env(monkeypatch, tmp_path)
        migrate_data_layout()
        assert not (tmp_path / "servers").exists()


class TestEffectiveJvmArgs:
    def test_none_preset_leaves_heap_to_memory_mb(self) -> None:
        args = effective_jvm_args(2048, "-Xmx8G", "none")
        assert args == []
        assert heap_flags(2048, args) == ["-Xmx2048M", "-Xms2048M"]

    def test_custom_preset_passes_args_verbatim(self) -> None:
        args = effective_jvm_args(2048, "-Xms4G -Xmx4G -XX:+UseZGC", "custom")
        assert args == ["-Xms4G", "-Xmx4G", "-XX:+UseZGC"]
        assert heap_flags(2048, args) == []

    def test_aikar_preset_sets_heap_from_memory_mb(self) -> None:
        args = effective_jvm_args(4096, "-Xmx8G", "aikar")
        assert args == aikar_flags(4096)
        assert "-Xmx4096M" in args and "-XX:+UseG1GC" in args
        assert heap_flags(4096, args) == []

    def test_aikar_large_heap_variant(self) -> None:
        assert "-XX:G1HeapRegionSize=8M" in aikar_flags(8192)
        assert "-XX:G1HeapRegionSize=16M" in aikar_flags(12288)

    def test_unknown_preset_raises(self) -> None:
        with pytest.raises(ValueError, match="Unknown flags preset"):
            effective_jvm_args(2048, "", "bogus")


class TestCleanupLoaderFiles:
    def test_removes_pre_1_17_forge_jars(self, tmp_path: Path) -> None:
        for name in ("forge-1.16.5-36.2.35.jar", "minecraft_server.1.16.5.jar", "run.sh", "user_jvm_args.txt"):
            (tmp_path / name).write_bytes(b"")
        (tmp_path / "libraries").mkdir()
        (tmp_path / "mods").mkdir()
        (tmp_path / "world").mkdir()
        cleanup_loader_files(tmp_path, "forge")
        assert sorted(p.name for p in tmp_path.iterdir()) == ["mods", "world"]

    def test_vanilla_is_noop(self, tmp_path: Path) -> None:
        (tmp_path / "forge-1.16.5-36.2.35.jar").write_bytes(b"")
        cleanup_loader_files(tmp_path, "vanilla")
        assert (tmp_path / "forge-1.16.5-36.2.35.jar").exists()


class TestSessions:
    def test_lists_newest_first_with_save(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        _env(monkeypatch, tmp_path)
        session_log_path("s", 1, datetime(2026, 1, 2, 3, 4, 5), "world").write_text("one\n")
        session_log_path("s", 2, datetime(2026, 1, 3, 3, 4, 5), "creative").write_text("two\n")
        # A log from before saves were recorded in the filename.
        (tmp_path / "logs" / "s" / "000003-2026-01-04T03-04-05.log").write_text("three\n")
        assert [(e.session_id, e.started_at, e.save) for e in list_sessions("s")] == [
            (3, "2026-01-04T03-04-05", ""),
            (2, "2026-01-03T03-04-05", "creative"),
            (1, "2026-01-02T03-04-05", "world"),
        ]
        assert read_session_log("s", 2) == ["two"]
        assert list_sessions("other") == []
        with pytest.raises(FileNotFoundError):
            read_session_log("s", 9)
        with pytest.raises(ValueError):
            list_sessions("../s")
