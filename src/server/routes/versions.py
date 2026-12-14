from litestar import get
from litestar.exceptions import HTTPException
from litestar.status_codes import HTTP_400_BAD_REQUEST
from litestar.status_codes import HTTP_404_NOT_FOUND
from litestar.status_codes import HTTP_500_INTERNAL_SERVER_ERROR

from server.datatypes import JavaRequirement
from server.java import is_java_downloaded
from server.java import list_downloaded_java_versions
from server.java import required_java_version
from server.mod_loaders import fetch_loader_versions
from server.version_data import VERSION_MAP
from server.versions import fetch_available_versions
from server.versions import get_data_version
from server.versions import list_downloaded_versions


@get("/api/versions")
async def api_versions(snapshots: bool = False) -> list[str]:
    try:
        return await fetch_available_versions(include_snapshots=snapshots)
    except RuntimeError as e:
        raise HTTPException(status_code=HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e)) from e


@get("/api/versions/map", sync_to_thread=False)
def api_versions_map() -> dict[str, int]:
    return {v: k for k, v in VERSION_MAP.items()}


@get("/api/versions/downloaded", sync_to_thread=False)
def api_downloaded_versions() -> list[str]:
    return list_downloaded_versions()


@get("/api/modloader/versions")
async def api_modloader_versions(loader: str, mc_version: str) -> list[str]:
    if loader not in ("forge", "neoforge", "fabric"):
        raise HTTPException(status_code=HTTP_400_BAD_REQUEST, detail=f"Unknown loader: {loader!r}")
    try:
        return await fetch_loader_versions(loader, mc_version)
    except RuntimeError as e:
        raise HTTPException(status_code=HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e)) from e


@get("/api/java/downloaded", sync_to_thread=False)
def api_java_downloaded() -> list[int]:
    return list_downloaded_java_versions()


@get("/api/java/required", sync_to_thread=False)
def api_java_required(mc_version: str) -> JavaRequirement:
    try:
        dv = get_data_version(mc_version)
    except KeyError:
        raise HTTPException(
            status_code=HTTP_404_NOT_FOUND, detail=f"Unknown Minecraft version: {mc_version!r}"
        ) from None
    try:
        java_ver = required_java_version(dv)
    except ValueError as e:
        raise HTTPException(status_code=HTTP_400_BAD_REQUEST, detail=str(e)) from e
    return JavaRequirement(java_version=java_ver, downloaded=is_java_downloaded(java_ver))
