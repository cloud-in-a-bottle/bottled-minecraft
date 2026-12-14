from dataclasses import dataclass
from typing import Annotated

from litestar import delete
from litestar import get
from litestar import post
from litestar.datastructures import UploadFile
from litestar.enums import RequestEncodingType
from litestar.exceptions import HTTPException
from litestar.params import Body
from litestar.status_codes import HTTP_201_CREATED
from litestar.status_codes import HTTP_204_NO_CONTENT
from litestar.status_codes import HTTP_400_BAD_REQUEST
from litestar.status_codes import HTTP_404_NOT_FOUND
from litestar.status_codes import HTTP_500_INTERNAL_SERVER_ERROR

from server.datatypes import SaveInfo
from server.datatypes import SaveRequest
from server.routes.servers import require_server
from server.routes.servers import require_stopped
from server.saves import create_save
from server.saves import delete_save
from server.saves import import_save
from server.saves import list_saves
from server.state import AppState


@get("/api/servers/{name:str}/saves", sync_to_thread=False)
def api_list_saves(name: str) -> list[SaveInfo]:
    require_server(name)
    return list_saves(name)


@post("/api/servers/{name:str}/saves", status_code=HTTP_201_CREATED)
async def api_create_save(name: str, data: SaveRequest) -> None:
    require_server(name)
    try:
        create_save(name, data.name)
    except ValueError as e:
        raise HTTPException(status_code=HTTP_400_BAD_REQUEST, detail=str(e)) from e


# Litestar binds multipart bodies to dataclasses, so this one is not an attrs class.
@dataclass
class _SaveImportForm:
    file: UploadFile
    name: str


@post("/api/servers/{name:str}/saves/import", status_code=HTTP_201_CREATED, request_max_body_size=None)
async def api_import_save(
    name: str, data: Annotated[_SaveImportForm, Body(media_type=RequestEncodingType.MULTI_PART)]
) -> None:
    require_server(name)
    try:
        zip_bytes = await data.file.read()
        import_save(name, data.name.strip(), zip_bytes)
    except ValueError as e:
        raise HTTPException(status_code=HTTP_400_BAD_REQUEST, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e)) from e


@delete("/api/servers/{name:str}/saves/{save:str}", status_code=HTTP_204_NO_CONTENT)
async def api_delete_save(name: str, save: str, app_state: AppState) -> None:
    require_server(name)
    require_stopped(app_state, name)
    try:
        delete_save(name, save)
    except ValueError as e:
        raise HTTPException(status_code=HTTP_400_BAD_REQUEST, detail=str(e)) from e
    except KeyError as e:
        raise HTTPException(status_code=HTTP_404_NOT_FOUND, detail=str(e)) from e
