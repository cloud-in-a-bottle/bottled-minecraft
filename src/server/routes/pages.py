from pathlib import Path

from litestar import MediaType
from litestar import get
from litestar.datastructures import CacheControlHeader
from litestar.static_files import create_static_files_router

_static = Path(__file__).parent.parent / "static"


@get("/", media_type=MediaType.HTML, sync_to_thread=False)
def index() -> str:
    return (_static / "index.html").read_text()


@get("/app.js", media_type="application/javascript", sync_to_thread=False)
def app_js() -> str:
    return (_static / "app.js").read_text()


# Stylesheets, fonts and images. Their URLs never change between releases, so caches must revalidate them: a cached
# copy from an older release would style the new page with the old rules.
static_files = create_static_files_router(
    path="/static",
    directories=[_static / "assets"],
    cache_control=CacheControlHeader(no_cache=True),
)
