"""A preview on a loopback host in a real Chrome, through the whole ingress.

Installations with ``PUBLIC_URL`` on localhost and ``PREVIEW_PORTS`` serve
previews from ``http://127.0.0.1:<port>``: an address that looks like the
workspace's own machine. Chrome logs in to the backend's ASGI app on a real
port; a local aiohttp server plays the workspace process behind it.
"""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import pytest
import uvicorn
from aiohttp import web
from asgiref.sync import sync_to_async

from apps.gateway.services.backends import WorkspaceBackendService
from apps.harness.browser.cdp import CdpConnection
from apps.previews.realtime import ingress
from apps.previews.services import PreviewService
from tests.apps.gateway.backend_fixtures import process
from tests.apps.gateway.upstream_fixtures import close_streams
from tests.apps.harness.browser.chrome_fixtures import (
    chrome_devtools,
    evaluate,
    open_tab,
)
from tests.apps.previews.conftest import build_preview_world
from tests.apps.previews.realtime.test_ingress import (
    ROUTER,
    LocalWorkspace,
    OwnerRunners,
)

pytestmark = pytest.mark.django_db(transaction=True)

#: What the page has in its HTML and adds with a script later, like an SPA.
_ELEMENTS = """
<form action="/session"><button formaction="/session">Go</button></form>
<a href="/about">About</a><a href="http://localhost:8000/docs">Docs</a>
<img src="/logo.svg" srcset="/logo.svg 1x, http://localhost:8000/logo.svg 2x">
<video poster="/logo.svg"></video><object data="/logo.svg"></object>
"""
_PAGE = f"""<!doctype html><html><head><title>loading</title></head><body>
<main>{_ELEMENTS}</main><aside></aside>
<script>
addEventListener('load', () => {{
  document.querySelector('aside').innerHTML = {json.dumps(_ELEMENTS)};
  setTimeout(() => {{ document.title = 'ready'; }}, 100);
}});
</script></body></html>"""
#: The URL attributes of an element list, in document order.
_URLS = """[...document.querySelectorAll('%s *')].flatMap((element) =>
  ['action', 'formaction', 'href', 'src', 'srcset', 'poster', 'data']
    .filter((name) => element.hasAttribute(name))
    .map((name) => element.getAttribute(name)))"""


@dataclass
class App:
    """The workspace's web app: a login form that redirects to its own host."""

    port: int = 0
    paths: list[str] = field(default_factory=list[str])

    async def answer(self, request: web.Request) -> web.Response:
        if request.path != "/favicon.ico":
            self.paths.append(f"{request.method} {request.path}")
        if request.path == "/session":
            # Absolute, as frameworks behind a proxy build it.
            host = request.headers["X-Forwarded-Host"]
            raise web.HTTPFound(f"http://{host}/welcome")
        if request.path == "/logo.svg":
            svg = '<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>'
            return web.Response(text=svg, content_type="image/svg+xml")
        text = "<title>welcome</title>" if request.path == "/welcome" else _PAGE
        return web.Response(text=text, content_type="text/html")


@pytest.fixture
async def app() -> AsyncIterator[App]:
    running = App()
    server = web.Application()
    server.router.add_route("*", "/{path:.*}", running.answer)
    runner = web.AppRunner(server)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    running.port = runner.addresses[0][1]
    yield running
    await close_streams()
    await runner.cleanup()


@pytest.fixture(params=["127.0.0.1", "localhost"])
async def entry_url(request, settings, monkeypatch, app: App) -> AsyncIterator[str]:
    """The backend on a real port of a loopback host; the preview's login URL."""
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
        settings.PUBLIC_URL = f"http://{request.param}"
        settings.PREVIEW_DOMAIN = ""
        settings.PREVIEW_PORTS = str(port)
        world = await sync_to_async(build_preview_world)()

        async def accessor(_workspace_id):
            return LocalWorkspace(app.port)

        service = WorkspaceBackendService(
            runners=lambda: OwnerRunners(world.owner.id, process("web")),
            accessor_factory=accessor,
        )
        monkeypatch.setattr(ingress, "get_backend_service", lambda: service)
        entry = await sync_to_async(PreviewService().entry)(
            world.key, "/", grant=world.grant(), organization_id=world.org.id
        )
        server = uvicorn.Server(
            uvicorn.Config(ROUTER, lifespan="off", log_config=None, access_log=False)
        )
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        yield entry.url
        server.should_exit = True
        await serving


@pytest.fixture
async def cdp() -> AsyncIterator[CdpConnection]:
    async with chrome_devtools() as connection:
        yield connection


async def _wait_for_title(cdp: CdpConnection, session: str, title: str) -> None:
    current = None
    for _ in range(200):
        current = await evaluate(cdp, session, "document.title")
        if current == title:
            return
        await asyncio.sleep(0.05)
    pytest.fail(f"The page shows {current!r} instead of {title!r}")


async def test_a_loopback_preview_loads_and_submits_forms(
    cdp: CdpConnection, entry_url: str, app: App
) -> None:
    session = await open_tab(cdp, entry_url)
    await _wait_for_title(cdp, session, "ready")

    origin = entry_url.split("/__opencuria/")[0]
    other = f"{origin}/__opencuria/port/8000"
    for part in ("main", "aside"):
        assert await evaluate(cdp, session, _URLS % part) == [
            "/session",
            "/session",
            "/about",
            f"{other}/docs",
            "/logo.svg",
            f"/logo.svg 1x, {other}/logo.svg 2x",
            "/logo.svg",
            "/logo.svg",
        ]

    await evaluate(cdp, session, "document.querySelector('button').click()")
    await _wait_for_title(cdp, session, "welcome")
    assert await evaluate(cdp, session, "location.href") == f"{origin}/welcome"
    assert app.paths[-2:] == ["GET /session", "GET /welcome"]
