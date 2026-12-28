"""Take a running Codex turn out of its worker."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable

from .protocol import CodexProtocol, CodexProtocolError, Message
from .safe_point import SafePoint
from .session_store import OpenCalls

#: Seconds until an interrupted turn has to end.
_END_SECONDS = 15.0
#: Seconds a turn that stays waits for what its hold still has to do.
_STOP_SECONDS = 5.0


class TurnDeparture:
    """Waits until the turn may leave and ends it in the running app-server."""

    def __init__(
        self,
        point: SafePoint,
        rpc: CodexProtocol,
        turn: Message,
        prepare: Callable[[OpenCalls], Awaitable[None]],
    ) -> None:
        """Await *prepare* at the safe point, then interrupt *turn*."""
        self.point = point
        self._rpc, self._turn, self._prepare = rpc, turn, prepare
        self._followed = asyncio.Event()
        self._task = asyncio.create_task(self._run())

    async def finish(self) -> None:
        """Wait for the last steps, now that the turn was followed to its end.

        Raises:
            Exception: When the turn was not brought to its end in order.
        """
        self._followed.set()
        await self._task

    async def stop(self) -> None:
        """Keep the turn here: it ended, or somebody stops it."""
        self.point.close()
        # A call to the app-server that is cut short ends its protocol.
        await asyncio.wait({self._task}, timeout=_STOP_SECONDS)
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)

    async def _run(self) -> None:
        try:
            found = await self.point.reach()
        except CodexProtocolError:
            return  # Whoever follows the turn gets it, too.
        if found is None:
            return
        try:
            await self._prepare(found)
        except Exception:
            self._rpc.fail(CodexProtocolError("Codex turn could not be prepared"))
            raise
        # Nothing runs any more: a turn that does not end ends with its process.
        with contextlib.suppress(CodexProtocolError, TimeoutError):
            await self._rpc.request("turn/interrupt", self._turn)
        try:
            await asyncio.wait_for(self._followed.wait(), _END_SECONDS)
        except TimeoutError:
            self._rpc.fail(CodexProtocolError("Codex did not end its turn"))
