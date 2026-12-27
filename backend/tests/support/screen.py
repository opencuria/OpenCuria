"""A client's terminal, opened over the REST API and shown over its Socket.IO wire."""

from __future__ import annotations

import base64
from collections.abc import Mapping

from tests.apps.harness.support.helpers import poll_until
from tests.support.api_server import ApiServer, Peer, World

#: The namespace of the clients.
FRONTEND = "/frontend,"


async def start_terminal(api: ApiServer, world: World) -> None:
    """Ask for a new terminal, as the user of *world*."""
    async with api.http as http:
        answer = await http.post(
            f"/api/v1/workspaces/{world.workspace.id}/terminal/",
            json={},
            headers={
                "Authorization": f"Bearer {world.token}",
                "X-Organization-Id": str(world.workspace.runner.organization_id),
            },
        )
    assert answer.status_code == 202, answer.text


class Screen:
    """A client's terminal, which shows every byte once."""

    def __init__(self, names: Mapping[str, str]) -> None:
        #: The ids of its workspace and terminal.
        self._names = names
        self.shown = b""

    async def attach(self, browser: Peer) -> None:
        """Show the terminal in *browser*, from where this screen ended."""
        self._browser = browser
        self._refusals = 0
        await self._ask()

    async def _ask(self) -> None:
        attach = {**self._names, "position": len(self.shown)}
        await self._browser.say("frontend:terminal_attach", attach, namespace=FRONTEND)

    async def _is_attached(self) -> bool:
        """Whether it is; what was refused for now is asked again, as the apps do."""
        refusals = len(self._browser.events("terminal:error"))
        if refusals > self._refusals:
            self._refusals = refusals
            await self._ask()
        return bool(self._browser.events("terminal:attached"))

    async def type(self, text: bytes, within: float = 10) -> None:
        """Send what the user types, as the apps do: once the terminal is attached."""
        browser = self._browser
        try:
            await poll_until(self._is_attached, within=within)
        except TimeoutError:
            raise AssertionError(f"Not attached: {browser.heard[-10:]}") from None
        data = base64.b64encode(text).decode()
        typed = {**self._names, "data": data}
        await browser.say("frontend:terminal_input", typed, namespace=FRONTEND)

    async def shows(self, text: bytes, within: float = 10) -> None:
        """Wait until the screen shows exactly *text*."""

        def is_shown() -> bool:
            heard = self._browser.events("terminal:output")
            for output in sorted(heard, key=lambda output: output["position"]):
                known = len(self.shown) - output["position"]
                if known < 0:
                    break  # What is new came before the repetition of the rest.
                self.shown += base64.b64decode(output["data"])[known:]
            return self.shown == text

        try:
            await poll_until(is_shown, within=within, interval=0.02)
        except TimeoutError:
            raise AssertionError(f"The screen shows {self.shown!r}") from None
