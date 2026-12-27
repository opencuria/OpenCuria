"""Bring a running Codex turn to rest, so that another worker may continue it.

Codex carries its turn out by itself, so nothing tells when it does nothing. A
:class:`TurnHold` in front of its next step makes such a moment: either the turn
waits before a request to its model, with the outputs of all calls recorded, or
all it waits for is its user. What only lives in the process keeps the turn here.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Protocol

import structlog

from apps.harness.contracts.handover import PauseGate, PauseLevel

from .activity import TurnActivity
from .hold import EVERYTHING, NOTHING, REQUESTS, TurnHold
from .protocol import CodexProtocolError, Message
from .session_store import OpenCalls

log = structlog.get_logger(__name__)

#: Seconds after which Codex has reported every call that passed before a hold.
SETTLE_SECONDS = 3.0
#: Seconds until a hold or a look that failed is tried again.
RETRY_SECONDS = 5.0
#: Seconds of failing looks after which the turn goes on here instead.
PATIENCE_SECONDS = 60.0

#: Calls that run or await a script; the turn takes along what the script did.
_SCRIPT_CALLS = frozenset({"exec", "wait"})


class NotificationSource(Protocol):
    """Where the notifications of the turn come from."""

    #: How many arrived so far.
    received: int


class SafePoint:
    """Tells the :class:`PauseGate` of a run tree when its Codex turn rests.

    While the turn runs, its own unit of the tree's work is given back and an
    anchor stands for it. The anchor lets go only in the instant in which the
    turn rests, so the tree leaves then or not at all.
    """

    def __init__(
        self,
        gate: PauseGate,
        hold: TurnHold,
        activity: TurnActivity,
        source: NotificationSource,
        look: Callable[[], Awaitable[OpenCalls]],
    ) -> None:
        """Watch the turn of *activity*; *look* reads its open calls."""
        self._gate, self._hold, self._activity = gate, hold, activity
        self._source, self._look = source, look
        #: How many notifications were followed, of all since the process began.
        self._handled = 0
        #: This turn cannot be stored, or its calls cannot be read.
        self._unfit = False
        #: When the first of the looks since the last good one failed.
        self._blind_since: float | None = None
        #: The round whose request passes, because something waits behind it.
        self._passed = -1
        self._still = False
        self._closed = False
        self._changed = asyncio.Event()
        # The gate knows its anchors by identity.
        self._anchor = self._holds
        gate.anchor(self._anchor, firm=True)
        gate.watch(self._changed.set)
        gate.end()

    def close(self) -> None:
        """Count as work again: the turn is over, or somebody stops it."""
        if not self._closed:
            self._closed = True
            self._gate.begin()

    def observe(self, method: str, params: Message) -> None:
        """Follow one notification of the turn, after it was projected."""
        self._handled += 1
        self._hold.observe(method, params)
        self._activity.observe(method, params)
        self._changed.set()

    async def reach(self) -> OpenCalls | None:
        """Wait until the tree leaves; return what the model waits for then.

        None when the turn was closed before.

        Raises:
            CodexProtocolError: When Codex is gone.
        """
        while not self._closed:
            self._changed.clear()
            pause: float | None = None
            try:
                if self._blocks():
                    self._passed = self._activity.rounds
                wanted = self._wanted()
                if wanted != self._hold.placed:
                    await self._hold.place(wanted)
                    continue
                if self._at_rest():
                    found = await self._examine()
                    pause = self._consider(found)
                    if self._gate.leaving:
                        return found
            except CodexProtocolError:
                raise
            except Exception:
                # The workspace is probably away for a moment.
                log.warning("codex_safe_point_missed", exc_info=True, secret_safe=True)
                pause = RETRY_SECONDS
            await self._wait(pause)
        return None

    def _holds(self) -> bool:
        return not (self._still or self._gate.leaving)

    def _blocks(self) -> bool:
        """Whether an action waits for the request that is held, as compaction does."""
        return (
            self._up_to_date()
            and self._hold.holds_request(self._activity.thread)
            and not self._activity.quiet
        )

    def _wanted(self) -> frozenset[str]:
        """Return the steps that must not begin, for the turn to come to rest."""
        if self._closed or self._hold.refused or self._unfit:
            return NOTHING
        if not self._up_to_date():
            return self._hold.placed
        level = self._gate.pressing(self._anchor)
        if level is PauseLevel.STAY or self._activity.background:
            return NOTHING
        if self._gate.asking and self._activity.quiet:
            return EVERYTHING
        if level < PauseLevel.SAFE_POINT or self._passed == self._activity.rounds:
            return NOTHING
        return REQUESTS

    def _up_to_date(self) -> bool:
        """Whether everything Codex reported so far was handled."""
        return self._handled == self._source.received

    def _at_rest(self) -> bool:
        return (
            bool(self._hold.placed)
            and self._up_to_date()
            and self._activity.quiet
            and self._gate.idle
            and (
                self._hold.placed == EVERYTHING
                or self._hold.holds_request(self._activity.thread)
            )
        )

    async def _examine(self) -> OpenCalls:
        """Look at the open calls. The hold does not outlast looks that fail."""
        try:
            found = await self._look()
        except Exception:
            now = asyncio.get_running_loop().time()
            if self._blind_since is None:
                self._blind_since = now
            self._unfit = now - self._blind_since >= PATIENCE_SECONDS
            raise
        self._blind_since = None
        return found

    def _consider(self, found: OpenCalls) -> float | None:
        """Let the tree leave if the turn rests, or say when to look again."""
        if not found.fits:
            log.warning("codex_state_too_large_to_move")
            self._unfit = True
            return 0
        if self._wanted() != self._hold.placed or not self._at_rest():
            return 0  # Something happened during the look.
        if self._hold.placed == REQUESTS:
            if found.scripts:
                self._passed = self._activity.rounds
                return 0
        elif self._hold.age < SETTLE_SECONDS and self._may_be_running(found):
            return SETTLE_SECONDS - self._hold.age
        self._still = True
        try:
            self._gate.reconsider()
        finally:
            self._still = False
        return RETRY_SECONDS

    def _may_be_running(self, found: OpenCalls) -> bool:
        """Whether a call could have begun that Codex did not report yet."""
        explained = self._activity.managed.keys() | self._hold.held_calls()
        return found.scripts > 0 or any(
            name not in _SCRIPT_CALLS and call_id not in explained
            for call_id, name in found.calls.items()
        )

    async def _wait(self, seconds: float | None) -> None:
        """Wait for a change, at most for *seconds*."""
        try:
            await asyncio.wait_for(self._changed.wait(), seconds)
        except TimeoutError:
            return
