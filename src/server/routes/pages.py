from pathlib import Path

from litestar import MediaType
from litestar import get

_static = Path(__file__).parent.parent / "static"


@get("/", media_type=MediaType.HTML, sync_to_thread=False)
def index() -> str:
    return (_static / "index.html").read_text()


@get("/app.js", media_type="application/javascript", sync_to_thread=False)
def app_js() -> str:
    return (_static / "app.js").read_text()
