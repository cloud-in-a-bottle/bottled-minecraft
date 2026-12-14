import hashlib
import json
import os
import zipfile
from pathlib import Path

import attr
import httpx

from server.datatypes import VersionMeta

_MANIFEST_URL = "https://launchermeta.mojang.com/mc/game/version_manifest_v2.json"
# Versions too old to declare a Java runtime in their metadata run on Java 8, as in the official launcher.
_DEFAULT_JAVA_VERSION = 8


def _versions_dir() -> Path:
    return Path(os.environ["OPENHOST_APP_TEMP_DIR"]) / "versions"


def version_jar_path(version: str) -> Path:
    return _versions_dir() / f"{version}.jar"


def _meta_path(version: str) -> Path:
    return _versions_dir() / f"{version}.json"


def list_downloaded_versions() -> list[str]:
    d = _versions_dir()
    if not d.exists():
        return []
    return sorted(p.stem for p in d.iterdir() if p.suffix == ".jar")


def cached_version_meta(version: str) -> VersionMeta | None:
    """The metadata saved alongside a downloaded JAR, or None when the version has not been downloaded."""
    if not version_jar_path(version).exists() or not _meta_path(version).exists():
        return None
    return VersionMeta(**json.loads(_meta_path(version).read_text()))


async def fetch_version_meta(version: str) -> VersionMeta:
    """Look a version up in Mojang's manifest and read its metadata. Raises RuntimeError for unknown versions."""
    try:
        async with httpx.AsyncClient() as client:
            return await _fetch_version_meta(client, version)
    except httpx.TimeoutException:
        raise RuntimeError(f"Timed out fetching metadata for Minecraft {version}") from None
    except httpx.HTTPStatusError as e:
        raise RuntimeError(f"HTTP {e.response.status_code} fetching metadata for Minecraft {version}") from e
    except httpx.RequestError as e:
        raise RuntimeError(f"Network error fetching metadata for Minecraft {version}: {e}") from e


async def _fetch_version_meta(client: httpx.AsyncClient, version: str) -> VersionMeta:
    manifest_r = await client.get(_MANIFEST_URL, timeout=10)
    manifest_r.raise_for_status()
    entry = next((v for v in manifest_r.json()["versions"] if v["id"] == version), None)
    if entry is None:
        raise RuntimeError(f"Unknown Minecraft version: {version}")
    meta_r = await client.get(entry["url"], timeout=10)
    meta_r.raise_for_status()
    meta = meta_r.json()
    server_dl = meta.get("downloads", {}).get("server")
    if server_dl is None:
        raise RuntimeError(f"Minecraft {version} has no server download")
    java_version = int(meta.get("javaVersion", {}).get("majorVersion", _DEFAULT_JAVA_VERSION))
    return VersionMeta(name=version, jar_url=server_dl["url"], jar_sha1=server_dl["sha1"], java_version=java_version)


async def download_version(version: str) -> VersionMeta:
    """Download the server JAR for a version (verifying its checksum) and save its metadata next to it."""
    try:
        async with httpx.AsyncClient() as client:
            meta = await _fetch_version_meta(client, version)
            dest = version_jar_path(version)
            dest.parent.mkdir(parents=True, exist_ok=True)
            h = hashlib.sha1()
            with dest.open("wb") as f:
                async with client.stream("GET", meta.jar_url, timeout=300) as r:
                    r.raise_for_status()
                    async for chunk in r.aiter_bytes(65536):
                        f.write(chunk)
                        h.update(chunk)
            if h.hexdigest() != meta.jar_sha1:
                dest.unlink()
                raise RuntimeError(f"SHA1 mismatch for {version}: expected {meta.jar_sha1}, got {h.hexdigest()}")
            _meta_path(version).write_text(json.dumps(attr.asdict(meta)))
            return meta
    except httpx.TimeoutException:
        raise RuntimeError(f"Timed out while downloading Minecraft {version}") from None
    except httpx.HTTPStatusError as e:
        raise RuntimeError(f"HTTP {e.response.status_code} while downloading Minecraft {version}") from e
    except httpx.RequestError as e:
        raise RuntimeError(f"Network error while downloading Minecraft {version}: {e}") from e


async def ensure_version(version: str) -> VersionMeta:
    """Return the version's metadata, downloading the JAR first if it is not cached."""
    cached = cached_version_meta(version)
    if cached is not None:
        return cached
    return await download_version(version)


async def fetch_available_versions(include_snapshots: bool = False) -> list[str]:
    try:
        async with httpx.AsyncClient() as client:
            r = await client.get(_MANIFEST_URL, timeout=10)
            r.raise_for_status()
            data = r.json()
    except httpx.TimeoutException:
        raise RuntimeError("Timed out fetching Minecraft version list") from None
    except httpx.HTTPStatusError as e:
        raise RuntimeError(f"HTTP {e.response.status_code} fetching Minecraft version list") from e
    except httpx.RequestError as e:
        raise RuntimeError(f"Network error fetching Minecraft version list: {e}") from e
    return [v["id"] for v in data["versions"] if include_snapshots or v["type"] == "release"]


def read_jar_version_name(jar_path: Path) -> str | None:
    """The version id recorded inside a server JAR (1.14+), used to identify JARs left in old server directories."""
    try:
        with zipfile.ZipFile(jar_path) as zf:
            with zf.open("version.json") as f:
                data = json.loads(f.read())
    except (KeyError, zipfile.BadZipFile, json.JSONDecodeError):
        return None
    name = data.get("id")
    return str(name) if name else None
