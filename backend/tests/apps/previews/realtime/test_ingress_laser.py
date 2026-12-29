"""The laser pointer of voice recordings on a preview's page, in a real Chrome.

A page stands in for the web app and frames an app that is hard to restyle: a
policy without inline styles, ``!important`` cursors, a shadow root and
adopted style sheets of its own.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
from aiohttp import web

from apps.harness.browser.cdp import CdpConnection
from apps.previews.realtime import ingress
from tests.apps.harness.browser.chrome_fixtures import (
    chrome_devtools,
    evaluate,
    open_tab,
)

_LASER = (
    "url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' "
    "width='24' height='24'/%3E\") 12 12, crosshair"
)
_POLICY = "default-src 'self'; img-src 'self' data:"
_WEB_APP = """<!doctype html><body style="margin:0">
<iframe src="/app" style="border:0;width:600px;height:400px"></iframe>"""
_APP = """<!doctype html><html><head><script src="/bridge.js"></script>
<link rel="stylesheet" href="/app.css"></head>
<body><p>Text</p><a href="/x">Link</a><button>Save</button><input>
<my-card></my-card><script src="/app.js"></script></body></html>"""
_APP_CSS = """body { margin: 0 } button { cursor: help !important }
my-card { display: block; position: absolute; top: 200px; width: 100px }"""
_APP_JS = """
const own = new CSSStyleSheet();
own.replaceSync('p { color: rgb(1, 2, 3) }');
window.restyle = () => { document.adoptedStyleSheets = [own]; };
window.ask = (message) => { window.postMessage(message, '*'); };
restyle();
const root = document.querySelector('my-card').attachShadow({ mode: 'open' });
const look = new CSSStyleSheet();
look.replaceSync('b { display: block; height: 50px; cursor: pointer }');
root.adoptedStyleSheets = [look];
root.append(document.createElement('b'));
window.ready = true;
"""
#: The cursor of every element, as names: the laser's address is long.
_CURSORS = """(() => {
  const page = app.document;
  const shown = (element) => app.getComputedStyle(element).cursor
    .replace(/^url.*svg.* 12 12, crosshair$/, 'laser');
  return Object.fromEntries([
    ...['p', 'a', 'button', 'input'].map((name) => [name, page.querySelector(name)]),
    ['shadow', page.querySelector('my-card').shadowRoot.querySelector('b')],
  ].map(([name, element]) => [name, shown(element)]));
})()"""
#: How many style sheets the app's document and its shadow root adopted.
_SHEETS = """[app.document, app.document.querySelector('my-card').shadowRoot]
  .map((root) => root.adoptedStyleSheets.length)"""
_OWN_CURSORS = {
    "p": "auto",
    "a": "pointer",
    "button": "help",
    "input": "text",
    "shadow": "pointer",
}
_ALL_LASER = dict.fromkeys(_OWN_CURSORS, "laser")


def _observation(*, enabled: bool) -> str:
    """What the web app posts to the bridge while (or after) it records."""
    return json.dumps(
        {
            "type": "opencuria:preview-observe",
            "sessionId": "s1",
            "enabled": enabled,
            "cursor": _LASER,
        }
    )


@dataclass
class Page:
    """The web app's tab with the preview in its iframe."""

    cdp: CdpConnection
    session: str

    async def run(self, expression: str) -> object:
        """Evaluate an expression; ``app`` is the previewed app's window."""
        frame = "document.querySelector('iframe').contentWindow"
        return await evaluate(
            self.cdp, self.session, f"((app) => ({expression}))({frame})"
        )

    async def observe(self, *, enabled: bool) -> None:
        """Ask the bridge like a recording does, and wait until it was heard."""
        message = _observation(enabled=enabled)
        await self.run(f"app.postMessage({message}, location.origin)")
        await self.settle()

    async def settle(self) -> None:
        """Let the messages posted so far arrive."""
        await self.cdp.call(
            "Runtime.evaluate",
            {
                "expression": "new Promise((done) => setTimeout(done, 50))",
                "awaitPromise": True,
            },
            session_id=self.session,
        )

    async def move_mouse(self, x: int, y: int) -> None:
        await self.cdp.call(
            "Input.dispatchMouseEvent",
            {"type": "mouseMoved", "x": x, "y": y},
            session_id=self.session,
        )


@pytest.fixture
async def origin() -> AsyncIterator[str]:
    """Serve the web app's page and the app it previews."""
    files = {
        "/": (_WEB_APP, "text/html"),
        "/app": (_APP, "text/html"),
        "/app.css": (_APP_CSS, "text/css"),
        "/app.js": (_APP_JS, "text/javascript"),
    }

    async def answer(request: web.Request) -> web.Response:
        if request.path == "/bridge.js":
            own = json.dumps(f"http://{request.host}")
            script = ingress._BRIDGE.replace(ingress._ORIGIN_PLACEHOLDER, own)
            return web.Response(text=script, content_type="text/javascript")
        text, kind = files.get(request.path, ("", "text/plain"))
        policy = {"Content-Security-Policy": _POLICY} if request.path == "/app" else {}
        return web.Response(text=text, content_type=kind, headers=policy)

    server = web.Application()
    server.router.add_get("/{path:.*}", answer)
    runner = web.AppRunner(server)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    yield f"http://127.0.0.1:{runner.addresses[0][1]}"
    await runner.cleanup()


@pytest.fixture
async def page(origin: str) -> AsyncIterator[Page]:
    async with chrome_devtools() as cdp:
        shown = Page(cdp, await open_tab(cdp, f"{origin}/"))
        for _ in range(200):
            if await shown.run("app.ready"):
                break
            await asyncio.sleep(0.05)
        else:
            pytest.fail("The previewed app did not load")
        yield shown


async def test_the_mouse_is_a_laser_exactly_while_the_web_app_records(
    page: Page,
) -> None:
    document = "app.document.documentElement.outerHTML"
    html = await page.run(document)
    assert "<my-card>" in str(html)
    await page.move_mouse(20, 220)
    assert await page.run(_CURSORS) == _OWN_CURSORS

    await page.observe(enabled=True)
    # Shadow roots are out of reach of the page's styles until the mouse is there.
    assert await page.run(_CURSORS) == {**_ALL_LASER, "shadow": "pointer"}
    await page.move_mouse(21, 221)
    assert await page.run(_CURSORS) == _ALL_LASER

    # The app cannot tell from its document, and keeps its own style sheets.
    assert await page.run(document) == html
    color = "app.getComputedStyle(app.document.querySelector('p')).color"
    assert await page.run(color) == "rgb(1, 2, 3)"

    await page.observe(enabled=False)
    assert await page.run(_CURSORS) == _OWN_CURSORS
    assert await page.run(_SHEETS) == [1, 1]
    await page.move_mouse(22, 222)
    assert await page.run(_CURSORS) == _OWN_CURSORS


async def test_the_laser_returns_after_the_app_replaced_its_style_sheets(
    page: Page,
) -> None:
    await page.observe(enabled=True)
    await page.run("app.restyle()")
    assert await page.run(_CURSORS) == _OWN_CURSORS
    # The web app renews its observation while it records.
    await page.observe(enabled=True)
    await page.observe(enabled=True)
    assert await page.run(_CURSORS) == {**_ALL_LASER, "shadow": "pointer"}
    assert await page.run(_SHEETS) == [2, 1]


async def test_the_app_itself_cannot_ask_for_a_laser(page: Page) -> None:
    await page.run(f"app.ask({_observation(enabled=True)})")
    await page.settle()
    assert await page.run(_CURSORS) == _OWN_CURSORS
