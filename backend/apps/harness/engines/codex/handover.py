"""Pause a Codex turn between two steps and go on with it in another worker.

Codex is interrupted while nothing runs. The next worker resumes its thread with a
new turn that begins with a note to the model instead of a message. What the chat
shows of open calls goes on, too.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial

from apps.harness.contracts.engine import RunResult
from apps.harness.contracts.handover import HANDOVER_FINISH, HandoverFailedError
from apps.harness.engines.shared.tasks import insist
from apps.harness.providers.base import Usage

from .activity import TurnActivity
from .carry import CodexState, pack_turn
from .continuation import continuation_note
from .departure import TurnDeparture
from .engine_base import CodexEngineBase
from .hold import TurnHold
from .home import OpenCalls, read_open_calls
from .protocol import CodexProtocol
from .safe_point import SafePoint
from .steers import SteerFeed
from .turn import TurnLaunch, TurnProcess

#: Seconds until every call of a turn that leaves was put off.
HAND_IN_SECONDS = 30.0


class CodexHandover(CodexEngineBase):
    """Pausing and continuing turns of :class:`CodexEngine`."""

    def _watch_departure(self, launch: TurnLaunch, rpc: CodexProtocol) -> TurnDeparture:
        """Let the turn leave this worker when that is asked for and possible."""
        home = self.session.home
        activity = TurnActivity(
            self.thread_id,
            self.turn_id,
            agents=lambda: self.projector.children,
            is_managed=self.projector.is_managed,
        )
        return TurnDeparture(
            SafePoint(
                self.opts.pause,
                TurnHold(rpc, self.accessor, home, launch.native_cwd),
                activity,
                rpc,
                partial(read_open_calls, self.accessor, home, self.thread_id),
            ),
            rpc,
            {"threadId": self.thread_id, "turnId": self.turn_id},
            partial(self._prepare_departure, activity),
        )

    async def _prepare_departure(
        self, activity: TurnActivity, found: OpenCalls
    ) -> None:
        """Write down what the next worker needs before the turn is interrupted."""
        async with asyncio.timeout(HAND_IN_SECONDS):
            await self.invoker.hand_in()
        self.stream.leave(
            Usage(used.input_tokens, used.output_tokens, used.total_tokens)
            for used in found.unreported
        )
        self._note = continuation_note(
            datetime.now(UTC),
            activity,
            found,
            self.invoker.put_off,
            moved_before=self._resumed is not None,
        )

    async def _hand_over(
        self, departure: TurnDeparture, steers: SteerFeed
    ) -> RunResult:
        """Return the state from which another worker continues the turn."""
        await steers.abandon()
        try:
            await departure.finish()
        except Exception as exc:
            raise HandoverFailedError("its turn could not be interrupted") from exc
        result = self._result()
        state = CodexState(
            thread=self.thread_id,
            note=self._note,
            usage=result.usage,
            output=result.output,
            put_off=self.invoker.put_off,
            unread=steers.unread(),
            once_approved=sorted(self.opts.once_approved),
            subagents=self.projector.children,
        )
        return replace(result, finish_reason=HANDOVER_FINISH, handover=pack_turn(state))

    async def _end_departed(self, process: TurnProcess) -> None:
        """End the process of an interrupted turn, which goes on elsewhere.

        Should nobody go on with it, its thread is as good as after any other end.

        Raises:
            HandoverFailedError: When the turn ends here instead.
        """
        lease = process.lease
        try:
            await process.server.close()
            await insist(lease.aclose)
            await self._owner(lease, "released")
        except Exception as exc:
            await self.invoker.finish_abandoned()
            raise HandoverFailedError("its process could not be ended") from exc
        await self.session.settle()
