"""Take over the managed streams an earlier runner process started."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import NamedTuple

import structlog

from src.runtime.managed_process import ProcessGoneError
from src.services.process_adoption import attach_if_started

from .admission import StreamBinding, lease_live
from .intents import StreamIntentRow
from .session import StreamEnd, StreamSession
from .start import StreamStarts

logger = structlog.get_logger(__name__)

#: Seconds until an unreachable guest is asked again; they double up to the last.
_FIRST_RETRY = 0.5
_LONGEST_RETRY = 10.0


class AdoptedStreams(NamedTuple):
    """What the runner's last process left to do."""

    #: Streams that may go on; they are attached in the background.
    sessions: list[StreamSession]
    #: Ends the backend does not know yet.
    ends: list[StreamEnd]


def _binding(row: StreamIntentRow) -> StreamBinding:
    """Return what a recorded stream was bound to."""
    return StreamBinding(
        uuid.UUID(row["workspace_id"]),
        row["instance_id"],
        row["connection_id"],
        {"lease_id": row["lease_id"], "epoch": row["epoch"]},
    )


class StreamAdoption(StreamStarts):
    """Continue the streams of live owners in the same guest boot."""

    async def adopt_streams(self) -> AdoptedStreams:
        """Take up the recorded streams, once and before the first request.

        The others are closed, also by the maintenance of the leases: together
        with what else their owners had. Of owners nobody knows only this is left.
        """
        adopted = AdoptedStreams([], [])
        if self.intent_store is None:
            return adopted
        for row in await self.intent_store.list_recoverable():
            end = row["end"]
            if end is not None and end.undelivered:
                adopted.ends.append(
                    StreamEnd(
                        row["connection_id"],
                        uuid.UUID(row["workspace_id"]),
                        end.exit_code,
                        end.error,
                    )
                )
            elif (
                row["state"] != "closing"
                and row["epoch"] == self.epoch
                and await self._owned(row)
            ):
                adopted.sessions.append(self._adopt(row))
            else:
                self._track(self._close_again(row["connection_id"]))
        return adopted

    async def _owned(self, row: StreamIntentRow) -> bool:
        """Whether the owner of the stream still holds its lease."""
        leases = self.lease_store
        return leases is not None and lease_live(
            await leases.get(row["lease_id"]), _binding(row)
        )

    async def _close_again(self, connection_id: str) -> None:
        """Close what the last process left without one that goes on."""
        await self.stream_close(connection_id)

    def _adopt(self, row: StreamIntentRow) -> StreamSession:
        binding = _binding(row)
        session = StreamSession(
            connection_id=binding.connection_id,
            workspace_id=binding.workspace_id,
            kind="process",
            handle=None,
            runtime=self._bound_runtime(binding.workspace_id),
            owner=binding.owner,
        )
        self._streams[binding.connection_id] = session
        session.adoption = asyncio.create_task(self._attach_adopted(session, row))
        return session

    async def _attach_adopted(
        self, session: StreamSession, row: StreamIntentRow
    ) -> None:
        """Attach as soon as the guest answers, while the owner's lease lasts."""
        pause = _FIRST_RETRY
        try:
            while not await self._attach_once(session, row):
                await asyncio.sleep(pause)
                pause = min(2 * pause, _LONGEST_RETRY)
        finally:
            session.spawn_settled.set()

    async def _attach_once(self, session: StreamSession, row: StreamIntentRow) -> bool:
        """Attach or find out why not; False if the guest cannot tell for now."""
        if not await self._owned(row):
            session.lost = "The owner of the stream has ended"
            return True
        token = row["guest_token"]
        try:
            session.handle = await attach_if_started(
                session.runtime,
                row["instance_id"],
                row["control_path"],
                json.loads(token) if token else None,
            )
        except ProcessGoneError as gone:
            session.lost = str(gone)
        except Exception:
            logger.info(
                "stream_adoption_pending",
                connection_id=session.connection_id,
                exc_info=True,
            )
            return False
        if session.handle is None and session.lost is None:
            # The last process ended before it could start this one.
            if session.confirmed:
                session.lost = "The process was never started"
            else:
                await self._forget([session])  # A repeated start does it now.
        logger.info(
            "stream_adopted",
            connection_id=session.connection_id,
            attached=session.handle is not None,
            reason=session.lost,
        )
        return True
