import re

import httpx
from openhost_test_harness import OpenhostStack
from playwright.sync_api import Page
from playwright.sync_api import expect


def test_health_endpoint(stack: OpenhostStack) -> None:
    response = httpx.get(f"{stack.app_url}/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_home_page_renders(stack: OpenhostStack, page: Page) -> None:
    stack.playwright_login(page)
    page.goto(stack.url)
    expect(page.get_by_role("heading", name="Minecraft Servers")).to_be_visible()
    expect(page.get_by_role("button", name="+ New server")).to_be_visible()


def test_home_page_assets_load(stack: OpenhostStack, page: Page) -> None:
    failed: list[str] = []
    page.on("requestfailed", lambda request: failed.append(request.url))
    page.on("response", lambda response: failed.append(response.url) if response.status >= 400 else None)
    stack.playwright_login(page)
    page.goto(stack.url)
    # Not "networkidle": the page holds an event stream open for as long as it's shown.
    page.wait_for_load_state("load")
    page.evaluate("document.fonts.ready")
    assert failed == []
    expect(page.locator("body")).to_have_css("font-family", re.compile(r"^\"?Inter"))


def test_static_assets_must_be_revalidated(stack: OpenhostStack) -> None:
    response = stack.owner_session.get(f"{stack.url}/static/css/app.css")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-cache"


def test_api_servers_returns_list(stack: OpenhostStack) -> None:
    response = stack.owner_session.get(f"{stack.url}/api/servers")
    assert response.status_code == 200
    servers = response.json()
    assert isinstance(servers, list)
    assert all("name" in s and "version" in s and "port" in s for s in servers)


def test_api_running_empty_on_startup(stack: OpenhostStack) -> None:
    response = stack.owner_session.get(f"{stack.url}/api/running")
    assert response.status_code == 200
    assert response.json() == []


def test_api_versions_returns_list(stack: OpenhostStack) -> None:
    response = stack.owner_session.get(f"{stack.url}/api/versions")
    assert response.status_code == 200
    versions = response.json()
    assert isinstance(versions, list)
    assert len(versions) > 0
    assert all(isinstance(v, str) for v in versions)


def test_start_nonexistent_server_fails(stack: OpenhostStack) -> None:
    response = stack.owner_session.post(f"{stack.url}/api/servers/no-such-server/start", json={"save": "world"})
    assert response.status_code == 404


def test_saves_of_nonexistent_server_fails(stack: OpenhostStack) -> None:
    response = stack.owner_session.get(f"{stack.url}/api/servers/no-such-server/saves")
    assert response.status_code == 404


def test_sessions_of_nonexistent_server_fails(stack: OpenhostStack) -> None:
    response = stack.owner_session.get(f"{stack.url}/api/servers/no-such-server/sessions")
    assert response.status_code == 404


def test_stop_nonexistent_session_fails(stack: OpenhostStack) -> None:
    response = stack.owner_session.post(f"{stack.url}/api/running/9999/stop")
    assert response.status_code == 404
