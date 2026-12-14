from litestar import get
from litestar.exceptions import HTTPException
from litestar.status_codes import HTTP_400_BAD_REQUEST
from litestar.status_codes import HTTP_500_INTERNAL_SERVER_ERROR

from server.datatypes import JavaRequirement
from server.java import is_java_downloaded
from server.mod_loaders import fetch_loader_versions
from server.versions import cached_version_meta
from server.versions import fetch_available_versions
from server.versions import fetch_version_meta
from server.versions import list_downloaded_versions


@get("/api/versions")
async def api_versions(snapshots: bool = False) -> list[str]:
    try:
        return await fetch_available_versions(include_snapshots=snapshots)
    except RuntimeError as e:
        raise HTTPException(status_code=HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e)) from e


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


@get("/api/java/required")
async def api_java_required(mc_version: str) -> JavaRequirement:
    """Which Java a version needs and whether it is already downloaded, for the create form's download hint."""
    meta = cached_version_meta(mc_version)
    if meta is None:
        try:
            meta = await fetch_version_meta(mc_version)
        except RuntimeError as e:
            raise HTTPException(status_code=HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e)) from e
    return JavaRequirement(java_version=meta.java_version, downloaded=is_java_downloaded(meta.java_version))
