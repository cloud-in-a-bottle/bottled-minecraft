import asyncio
import concurrent.futures
import hashlib
import importlib.util
import io
import zipfile as _zipfile
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import httpx
import pytest

from server.datatypes import StartRequest
from server.datatypes import WorldInfo
from server.java import required_java_version
from server.mod_loaders import cleanup_loader_files
from server.server import MinecraftServer
from server.state import AppState
from server.version_data import VERSION_MAP
from server.worlds import download_version
from server.worlds import ensure_version
from server.worlds import fetch_available_versions
from server.worlds import get_data_version
from server.worlds import get_version_string
from server.worlds import import_world_from_zip
from server.worlds import version_jar_path

# _VersionTableParser lives in the build script, not the runtime package.
_bvt_spec = importlib.util.spec_from_file_location(
    "build_version_table", Path(__file__).parent.parent / "scripts" / "build_version_table.py"
)
assert _bvt_spec is not None and _bvt_spec.loader is not None
_bvt = importlib.util.module_from_spec(_bvt_spec)
_bvt_spec.loader.exec_module(_bvt)
_VersionTableParser = _bvt._VersionTableParser


def _run(coro: Any) -> Any:
    """Run a coroutine in a fresh thread that has no existing event loop."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


class TestVersionTableParser:
    def test_extracts_version_mapping(self) -> None:
        html = """
        <table class="wikitable">
        <tr><th>Client version</th><th>Data version</th></tr>
        <tr><td><a>Java Edition 1.21.5</a></td><td>4325</td></tr>
        <tr><td><a>Java Edition 1.21.4</a></td><td>4189</td></tr>
        </table>
        """
        parser = _VersionTableParser()
        parser.feed(html)
        assert parser.result == {4325: "1.21.5", 4189: "1.21.4"}

    def test_strips_java_edition_prefix(self) -> None:
        html = '<table class="wikitable"><tr><td><a>Java Edition 26.2</a></td><td>4903</td></tr></table>'
        parser = _VersionTableParser()
        parser.feed(html)
        assert parser.result == {4903: "26.2"}

    def test_ignores_header_row(self) -> None:
        html = """
        <table class="wikitable">
        <tr><th>Client version</th><th>Data version</th></tr>
        <tr><td><a>Java Edition 1.21.5</a></td><td>4325</td></tr>
        </table>
        """
        parser = _VersionTableParser()
        parser.feed(html)
        assert len(parser.result) == 1

    def test_ignores_non_wikitable(self) -> None:
        html = '<table class="other"><tr><td><a>Java Edition 1.21.5</a></td><td>4325</td></tr></table>'
        parser = _VersionTableParser()
        parser.feed(html)
        assert parser.result == {}

    def test_skips_row_with_invalid_data_version(self) -> None:
        html = """
        <table class="wikitable">
        <tr><td><a>Java Edition 1.21.5</a></td><td>not-a-number</td></tr>
        <tr><td><a>Java Edition 1.21.4</a></td><td>4189</td></tr>
        </table>
        """
        parser = _VersionTableParser()
        parser.feed(html)
        assert parser.result == {4189: "1.21.4"}


class TestMinecraftServer:
    def _make(self, monkeypatch: pytest.MonkeyPatch, version: int = 4325, port: int = 25565) -> MinecraftServer:
        monkeypatch.setattr("server.server.get_version", lambda world: version)
        monkeypatch.setattr("server.server.get_world_port", lambda world: port)
        monkeypatch.setattr("server.server.get_world_loader_info", lambda world: ("vanilla", ""))
        monkeypatch.setattr("server.server.allocate_session_id", lambda: 0)
        return MinecraftServer(StartRequest(world="test", memory_mb=2048))

    def test_initially_not_running(self, monkeypatch: pytest.MonkeyPatch) -> None:
        assert not self._make(monkeypatch).is_running()

    def test_get_session_id(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("server.server.get_version", lambda world: 4325)
        monkeypatch.setattr("server.server.get_world_port", lambda world: 25565)
        monkeypatch.setattr("server.server.get_world_loader_info", lambda world: ("vanilla", ""))
        monkeypatch.setattr("server.server.allocate_session_id", lambda: 7)
        s = MinecraftServer(StartRequest(world="test", memory_mb=2048))
        assert s.get_session_id() == 7

    def test_getters_return_correct_values(self, monkeypatch: pytest.MonkeyPatch) -> None:
        s = self._make(monkeypatch, version=4325, port=25565)
        assert s.get_world() == "test"
        assert s.get_version() == 4325
        assert s.get_memory_mb() == 2048
        assert s.get_port() == 25565


class TestVersionLookup:
    def test_get_version_string(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setitem(VERSION_MAP, 4325, "1.21.5")
        assert get_version_string(4325) == "1.21.5"

    def test_get_version_string_missing_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("server.worlds.VERSION_MAP", {})
        with pytest.raises(KeyError):
            get_version_string(9999)

    def test_get_data_version_roundtrip(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setitem(VERSION_MAP, 4325, "1.21.5")
        assert get_data_version("1.21.5") == 4325

    def test_get_data_version_unknown_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("server.worlds.VERSION_MAP", {})
        with pytest.raises(KeyError):
            get_data_version("nonexistent-version")


class TestAppStateWorldInsertion:
    def test_worlds_inserted_alphabetically(self) -> None:
        state = AppState()
        for i, name in enumerate(["gamma", "alpha", "beta"]):
            state.worlds.append(WorldInfo(version=100, name=name, port=25565 + i))
            state.worlds.sort(key=lambda w: w.name)
        assert [w.name for w in state.worlds] == ["alpha", "beta", "gamma"]

    def test_world_inserted_into_existing_sorted_list(self) -> None:
        state = AppState()
        state.worlds = [
            WorldInfo(version=100, name="apple", port=25565),
            WorldInfo(version=100, name="cherry", port=25566),
        ]
        new_world = WorldInfo(version=100, name="banana", port=25567)
        state.worlds.append(new_world)
        state.worlds.sort(key=lambda w: w.name)
        assert [w.name for w in state.worlds] == ["apple", "banana", "cherry"]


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
_META = {"downloads": {"server": {"url": "http://files.example/server.jar", "sha1": _JAR_SHA1}}}

# Data version int for MC 1.21.5
_DV_1_21_5 = 4325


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


class TestDownloadVersion:
    def test_success_writes_jar(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("OPENHOST_APP_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("OPENHOST_APP_TEMP_DIR", str(tmp_path))
        client = _SequentialClient([_JsonResponse(_MANIFEST), _JsonResponse(_META)], stream_chunks=[_JAR_BYTES])
        monkeypatch.setattr(httpx, "AsyncClient", lambda: client)
        _run(download_version(_DV_1_21_5))
        assert version_jar_path(_DV_1_21_5).read_bytes() == _JAR_BYTES

    def test_unknown_version_raises_runtime_error(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("OPENHOST_APP_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("OPENHOST_APP_TEMP_DIR", str(tmp_path))
        manifest = {"versions": [{"id": "1.20.0", "type": "release", "url": "http://x"}]}
        monkeypatch.setattr(httpx, "AsyncClient", lambda: _SequentialClient([_JsonResponse(manifest)]))
        with pytest.raises(RuntimeError, match="Unknown Minecraft version: 1.21.5"):
            _run(download_version(_DV_1_21_5))

    def test_sha1_mismatch_raises_and_cleans_up(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("OPENHOST_APP_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("OPENHOST_APP_TEMP_DIR", str(tmp_path))
        bad_meta = {"downloads": {"server": {"url": "http://files.example/server.jar", "sha1": "deadbeef" * 5}}}
        client = _SequentialClient([_JsonResponse(_MANIFEST), _JsonResponse(bad_meta)], stream_chunks=[_JAR_BYTES])
        monkeypatch.setattr(httpx, "AsyncClient", lambda: client)
        with pytest.raises(RuntimeError, match="SHA1 mismatch"):
            _run(download_version(_DV_1_21_5))
        assert not version_jar_path(_DV_1_21_5).exists()

    def test_timeout_raises_runtime_error(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("OPENHOST_APP_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("OPENHOST_APP_TEMP_DIR", str(tmp_path))
        monkeypatch.setattr(httpx, "AsyncClient", lambda: _SequentialClient([httpx.TimeoutException("")]))
        with pytest.raises(RuntimeError, match="Timed out"):
            _run(download_version(_DV_1_21_5))

    def test_http_error_raises_runtime_error(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("OPENHOST_APP_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("OPENHOST_APP_TEMP_DIR", str(tmp_path))
        exc = httpx.HTTPStatusError("", request=httpx.Request("GET", "http://x"), response=httpx.Response(404))
        monkeypatch.setattr(httpx, "AsyncClient", lambda: _SequentialClient([exc]))
        with pytest.raises(RuntimeError, match="HTTP 404"):
            _run(download_version(_DV_1_21_5))

    def test_request_error_raises_runtime_error(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("OPENHOST_APP_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("OPENHOST_APP_TEMP_DIR", str(tmp_path))
        monkeypatch.setattr(httpx, "AsyncClient", lambda: _SequentialClient([httpx.ConnectError("")]))
        with pytest.raises(RuntimeError, match="Network error"):
            _run(download_version(_DV_1_21_5))


class TestEnsureVersion:
    def test_skips_download_if_jar_exists(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("OPENHOST_APP_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("OPENHOST_APP_TEMP_DIR", str(tmp_path))
        jar = version_jar_path(_DV_1_21_5)
        jar.parent.mkdir(parents=True, exist_ok=True)
        jar.write_bytes(b"existing")
        called: list[int] = []

        async def _fake_download(v: int) -> None:
            called.append(v)

        monkeypatch.setattr("server.worlds.download_version", _fake_download)
        _run(ensure_version(_DV_1_21_5))
        assert called == []

    def test_downloads_if_jar_missing(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("OPENHOST_APP_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("OPENHOST_APP_TEMP_DIR", str(tmp_path))
        called: list[int] = []

        async def _fake_download(v: int) -> None:
            called.append(v)

        monkeypatch.setattr("server.worlds.download_version", _fake_download)
        _run(ensure_version(_DV_1_21_5))
        assert called == [_DV_1_21_5]


class TestImportWorldFromZip:
    def _setup(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("OPENHOST_APP_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("OPENHOST_APP_TEMP_DIR", str(tmp_path))
        monkeypatch.setenv("OPENHOST_SQLITE_DEFAULT", str(tmp_path / "db.sqlite3"))
        monkeypatch.setitem(VERSION_MAP, 4325, "1.21.5")

    def _make_zip(self, files: dict[str, bytes], prefix: str = "") -> bytes:
        buf = io.BytesIO()
        with _zipfile.ZipFile(buf, "w") as zf:
            for path, content in files.items():
                zf.writestr(f"{prefix}{path}" if prefix else path, content)
        return buf.getvalue()

    def test_imports_flat_zip(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self._setup(monkeypatch, tmp_path)
        zip_bytes = self._make_zip({"level.dat": b"nbt", "eula.txt": b"eula=false"})
        import_world_from_zip(zip_bytes, "myworld", 25565, 4325)
        assert (tmp_path / "worlds" / "myworld" / "level.dat").read_bytes() == b"nbt"
        # eula.txt from the zip is overwritten with the enforced value
        assert (tmp_path / "worlds" / "myworld" / "eula.txt").read_text() == "eula=true\n"

    def test_imports_zip_with_top_level_folder(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self._setup(monkeypatch, tmp_path)
        zip_bytes = self._make_zip({"level.dat": b"nbt", "region/r.0.0.mca": b"chunk"}, prefix="myworld/")
        import_world_from_zip(zip_bytes, "imported", 25565, 4325)
        assert (tmp_path / "worlds" / "imported" / "level.dat").exists()
        assert (tmp_path / "worlds" / "imported" / "region" / "r.0.0.mca").read_bytes() == b"chunk"

    def test_raises_if_no_level_dat(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self._setup(monkeypatch, tmp_path)
        zip_bytes = self._make_zip({"server.properties": b"online-mode=false"})
        with pytest.raises(ValueError, match="level.dat"):
            import_world_from_zip(zip_bytes, "myworld", 25565, 4325)
        assert not (tmp_path / "worlds" / "myworld").exists()

    def test_raises_for_bad_zip(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self._setup(monkeypatch, tmp_path)
        with pytest.raises(ValueError, match="Invalid zip"):
            import_world_from_zip(b"not a zip", "myworld", 25565, 4325)
        assert not (tmp_path / "worlds" / "myworld").exists()

    def test_raises_if_world_already_exists(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self._setup(monkeypatch, tmp_path)
        (tmp_path / "worlds" / "myworld").mkdir(parents=True)
        with pytest.raises(ValueError, match="already exists"):
            import_world_from_zip(b"", "myworld", 25565, 4325)

    def test_rejects_path_traversal(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self._setup(monkeypatch, tmp_path)
        buf = io.BytesIO()
        with _zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("level.dat", b"nbt")
            zf.writestr("../sibling.txt", b"pwned")
        with pytest.raises(ValueError, match="unsafe path"):
            import_world_from_zip(buf.getvalue(), "myworld", 25565, 4325)
        assert not (tmp_path / "worlds" / "myworld").exists()
        assert not (tmp_path / "worlds" / "sibling.txt").exists()

    def test_cleans_up_dest_on_error(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self._setup(monkeypatch, tmp_path)
        zip_bytes = self._make_zip({"no_level_dat.txt": b"oops"})
        with pytest.raises(ValueError):
            import_world_from_zip(zip_bytes, "myworld", 25565, 4325)
        assert not (tmp_path / "worlds" / "myworld").exists()


class TestRequiredJavaVersion:
    def test_java_25_at_threshold(self) -> None:
        assert required_java_version(4764) == 25

    def test_java_21_between_thresholds(self) -> None:
        assert required_java_version(4671) == 21  # 1.21.11 — between 3827 and 4764

    def test_java_21_at_threshold(self) -> None:
        assert required_java_version(3827) == 21

    def test_java_17_just_below_java_21_threshold(self) -> None:
        assert required_java_version(3826) == 17

    def test_java_17_at_threshold(self) -> None:
        assert required_java_version(2848) == 17

    def test_java_16_just_below_java_17_threshold(self) -> None:
        assert required_java_version(2847) == 16

    def test_java_16_at_threshold(self) -> None:
        assert required_java_version(2714) == 16

    def test_java_8_just_below_java_16_threshold(self) -> None:
        assert required_java_version(2713) == 8

    def test_java_8_at_threshold(self) -> None:
        assert required_java_version(1122) == 8

    def test_raises_for_version_below_1_12(self) -> None:
        with pytest.raises(ValueError, match="predates supported range"):
            required_java_version(1121)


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
