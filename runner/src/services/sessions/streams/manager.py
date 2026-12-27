"""Stream shutdown: verified closes, owner and workspace cleanup."""

from __future__ import annotations

import asyncio
import uuid

import structlog
from typing_extensions import override

from src.runtime.base import RuntimeBackend

from .adoption import StreamAdoption
from .intents import StreamIntentRow
from .session import STREAM_SETTLE_TIMEOUT, StreamCloseResult, StreamSession

logger = structlog.get_logger(__name__)


def _give_up(session: StreamSession) -> None:
    """Take no more calls for *session* and stop attaching to its process."""
    session.closed = True
    if session.adoption is not None:
        session.adoption.cancel()


async def _settle(session: StreamSession | None) -> None:
    """Wait (bounded) until a pending spawn of *session* has settled."""
    if session is not None:
        await asyncio.wait_for(session.spawn_settled.wait(), STREAM_SETTLE_TIMEOUT)


async def _instance_absent(runtime: RuntimeBackend, instance_id: str) -> bool:
    """Whether the runtime explicitly reports the instance as absent."""
    try:
        return await runtime.workspace_exists(instance_id) is False
    except Exception:
        logger.debug("stream_instance_existence_unknown", exc_info=True)
        return False


class StreamManager(StreamAdoption):
    """Own workspace process and TCP streams and their verified cleanup."""

    @override
    async def stream_close(self, connection_id: str) -> StreamCloseResult:
        """Close a stream; managed failures remain durable and retryable.

        Managed callers join the same shielded closing task through spawn
        settlement. Streams without a durable intent are closed directly.
        """
        conn_id = self._sanitize_stream_connection_id(connection_id)
        session = self._streams.get(conn_id)
        record = await self.intent_store.get(conn_id) if self.intent_store else None
        if not record:
            return await self._close_direct(conn_id)
        if record["state"] == "closed":
            return {"connection_id": conn_id, "closed": True}
        if session is None:
            closed = await self._close_intent(record, None)
        else:
            if session.closing is None or session.closing.done():
                _give_up(session)
                session.closing = asyncio.create_task(
                    self._close_intent(record, session)
                )
            closed = await asyncio.shield(session.closing)
        return {"connection_id": conn_id, "closed": closed}

    async def _close_direct(self, conn_id: str) -> StreamCloseResult:
        """Close a stream without a durable intent (unmanaged)."""
        async with self._streams_guard:
            session = self._streams.pop(conn_id, None)
        if session is None:
            return {"connection_id": conn_id, "closed": False}
        session.closed = True
        if session.handle is None:
            return {"connection_id": conn_id, "closed": True}
        try:
            await session.runtime.process_close(session.handle)
        except Exception:
            logger.exception("stream_close_failed", connection_id=conn_id)
        logger.info("stream_closed", connection_id=conn_id, kind=session.kind)
        return {"connection_id": conn_id, "closed": True}

    async def _close_intent(
        self, record: StreamIntentRow, session: StreamSession | None
    ) -> bool:
        """Close a managed stream and record ``closed`` only once it is proven."""
        intents = self._intents()
        await intents.set_state(record["connection_id"], "closing")
        try:
            closed = await self._verified_close(record, session)
            if closed:
                await intents.set_state(record["connection_id"], "closed")
                await self._forget([] if session is None else [session])
        except Exception:
            logger.exception(
                "managed_stream_close_unverified", connection_id=record["connection_id"]
            )
            return False
        return closed

    async def _verified_close(
        self, record: StreamIntentRow, session: StreamSession | None
    ) -> bool:
        """Fence and close the stream, or prove its guest incarnation ended."""
        workspace_id = uuid.UUID(record["workspace_id"])
        runtime = self._bound_runtime(workspace_id)
        instance_id = record["instance_id"]
        if self._still_bound(workspace_id, instance_id) and await self._fence(
            runtime, record
        ):
            return await self._close_fenced(runtime, session)
        # Status/existence evidence must concern the OLD bound instance.
        # Never exec or signal a replacement, even if it is stopped.
        await _settle(session)
        return await self._incarnation_gone(runtime, instance_id)

    def _still_bound(self, workspace_id: uuid.UUID, instance_id: str) -> bool:
        """Whether the workspace still runs the instance the stream bound."""
        try:
            return self._targets.get_cached(workspace_id).instance_id == instance_id
        except ValueError:
            return False

    @staticmethod
    async def _fence(runtime: RuntimeBackend, record: StreamIntentRow) -> bool:
        """Fence late starts of the stream's process group and verify its end."""
        try:
            fenced = await runtime.close_managed_process(
                record["instance_id"], record["control_path"]
            )
        except Exception:
            # Unverified: the close falls back to incarnation evidence.
            logger.warning(
                "managed_stream_fence_failed",
                connection_id=record["connection_id"],
                exc_info=True,
            )
            return False
        return fenced is True

    @staticmethod
    async def _close_fenced(
        runtime: RuntimeBackend, session: StreamSession | None
    ) -> bool:
        """Release the local transport of a fenced stream once its spawn settled."""
        await _settle(session)
        if session is None or session.handle is None:
            return True
        return await runtime.process_close(session.handle) is True

    @staticmethod
    async def _incarnation_gone(runtime: RuntimeBackend, instance_id: str) -> bool:
        """Accept only successful, explicit old-incarnation death evidence.

        Paused/suspended guests retain their processes. Exceptions and unknown
        status are not evidence. Runtime status implementations must distinguish
        those states from power-off and confirmed domain absence.
        """
        try:
            status = await runtime.get_workspace_status(instance_id)
        except Exception:
            logger.debug("stream_instance_status_unknown", exc_info=True)
            return await _instance_absent(runtime, instance_id)
        return status.instance_id == instance_id and status.is_off

    async def confirm_workspace_ended(
        self,
        workspace_id: uuid.UUID,
        instance_id: str,
    ) -> bool:
        """Confirm the streams of a stopped or removed instance ended (internal).

        Never expose this as an untrusted RPC. Inspect the bound OLD runtime
        independently of current cache. A pending spawn must settle before
        death evidence is accepted; timeout retains all protective intents
        while a remote launch may still be in progress. Lifecycle must
        serialize stop/remove and resume with this hook.
        """
        intents = self.intent_store
        if not intents:
            return True
        rows = await intents.list_unfinished(str(workspace_id), instance_id)
        try:
            sessions = [
                self._streams[r["connection_id"]]
                for r in rows
                if r["connection_id"] in self._streams
            ]
            for session in sessions:
                _give_up(session)
                await _settle(session)
            runtime = self._bound_runtime(workspace_id)
            if rows and not await self._incarnation_gone(runtime, instance_id):
                return False
            for session in sessions:
                if session.handle:
                    await session.runtime.process_detach(session.handle)
            await intents.finish_workspace(str(workspace_id), instance_id)
            await self._forget(sessions)
        except Exception:
            logger.exception(
                "workspace_stream_confirmation_unverified", instance_id=instance_id
            )
            return False
        return True

    async def close_owner_streams(self, lease_id: str) -> bool:
        """Fence and kill an owner's tracked and recovery intents, never adopt."""
        if self.intent_store is None:
            return not any(
                s.owner is not None and s.owner["lease_id"] == lease_id
                for s in self._streams.values()
            )
        rows = await self.intent_store.owner_rows(lease_id)
        outcomes = await asyncio.gather(
            *(self.stream_close(r["connection_id"]) for r in rows)
        )
        return all(r["closed"] is True for r in outcomes)

    async def _close_managed(self, connection_ids: list[str]) -> int:
        """Close managed streams one by one; return how many were verified."""
        closed = 0
        for connection_id in connection_ids:
            result = await self.stream_close(connection_id)
            closed += int(result["closed"])
        return closed

    @staticmethod
    async def _close_unmanaged(
        sessions: list[StreamSession], event: str, reason: str
    ) -> int:
        """Close untracked sessions; failures are logged as *event*.

        Direct connections close at the same time: there may be many, and one
        to an app that stopped reading takes seconds.
        """

        async def close(session: StreamSession) -> bool:
            if session.handle is None:
                return False
            try:
                await session.runtime.process_close(session.handle)
            except Exception:
                logger.exception(
                    event, connection_id=session.connection_id, reason=reason
                )
                return False
            return True

        for session in sessions:
            session.closed = True
        closed = await asyncio.gather(*(close(s) for s in sessions if s.direct))
        closed += [await close(s) for s in sessions if not s.direct]
        return sum(closed)

    async def close_workspace_streams(
        self, workspace_id: uuid.UUID, *, reason: str = ""
    ) -> int:
        """Close every stream bound to *workspace_id*; return closed count."""
        closed = await self._close_managed(
            [
                s.connection_id
                for s in self._streams.values()
                if s.workspace_id == workspace_id and s.owner
            ]
        )
        async with self._streams_guard:
            targets = [
                conn_id
                for conn_id, session in self._streams.items()
                if session.workspace_id == workspace_id and not session.owner
            ]
            sessions = [self._streams.pop(conn_id) for conn_id in targets]
        closed += await self._close_unmanaged(
            sessions, "workspace_stream_close_failed", reason
        )
        if targets:
            logger.info(
                "workspace_streams_closed",
                workspace_id=str(workspace_id),
                count=closed,
                reason=reason,
            )
        return closed

    async def detach_all(self) -> None:
        """Leave managed streams to the runner's next process, close the others."""
        self._detached = True
        for session in self._streams.values():
            if session.adoption is not None:
                session.adoption.cancel()
        async with self._streams_guard:
            unmanaged = [s for s in self._streams.values() if s.owner is None]
            for session in unmanaged:
                self._streams.pop(session.connection_id)
        handles = [
            (s.runtime, s.handle)
            for s in self._streams.values()
            if s.handle is not None
        ]
        failures = await asyncio.gather(
            *(runtime.process_detach(handle) for runtime, handle in handles),
            return_exceptions=True,
        )
        for failure in failures:
            if failure is not None:
                logger.warning("stream_detach_failed", exc_info=failure)
        closed = await self._close_unmanaged(
            unmanaged, "stream_close_all_failed", "runner_shutdown"
        )
        logger.info("streams_detached", detached=len(handles), closed=closed)
