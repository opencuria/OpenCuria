"""Stream shutdown: verified closes, owner and workspace cleanup."""

from __future__ import annotations

import asyncio
import uuid

import structlog

from ....runtime.base import RuntimeBackend
from .session import STREAM_SETTLE_TIMEOUT, StreamSession
from .start import StreamStarts

logger = structlog.get_logger(__name__)


class StreamManager(StreamStarts):
    """Own workspace process and TCP streams and their verified cleanup."""

    async def stream_close(self, connection_id: str) -> dict[str, object]:
        """Close a stream; managed failures remain durable and retryable.

        Managed callers join the same shielded closing task through spawn
        settlement. Streams without a durable intent are closed directly.
        """
        conn_id = self._sanitize_stream_connection_id(connection_id)
        session = self._streams.get(conn_id)
        record = await self.intent_store.get(conn_id) if self.intent_store else None
        if record:
            if record["state"] == "closed":
                return {"connection_id": conn_id, "closed": True}
            if session:
                if session.closing is None or session.closing.done():
                    session.closed = True
                    session.closing = asyncio.create_task(
                        self._close_intent(record, session)
                    )
                closed = await asyncio.shield(session.closing)
            else:
                closed = await self._close_intent(record, None)
            return {"connection_id": conn_id, "closed": closed}
        conn_id = self._sanitize_stream_connection_id(connection_id)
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
        logger.info(
            "stream_closed",
            connection_id=conn_id,
            kind=session.kind,
        )
        return {
            "connection_id": conn_id,
            "closed": True,
        }

    async def _close_intent(
        self,
        record: dict,
        session: StreamSession | None,
    ) -> bool:
        await self.intent_store.set_state(record["connection_id"], "closing")
        try:
            workspace_id = uuid.UUID(record["workspace_id"])
            runtime = self._runtime or self._get_runtime(workspace_id)
            try:
                info = self._get_cached(workspace_id)
                same_instance = info.instance_id == record["instance_id"]
            except ValueError:
                same_instance = False
            if same_instance:
                try:
                    fenced = await runtime.close_managed_process(
                        record["instance_id"],
                        record["control_path"],
                    )
                except Exception:
                    fenced = False
                if fenced is True:
                    if session:
                        await asyncio.wait_for(
                            session.spawn_settled.wait(), STREAM_SETTLE_TIMEOUT
                        )
                        if session.handle:
                            outcome = await runtime.process_close(session.handle)
                            if outcome is not True:
                                return False
                else:
                    if session:
                        await asyncio.wait_for(
                            session.spawn_settled.wait(), STREAM_SETTLE_TIMEOUT
                        )
                    if not await self._incarnation_gone(runtime, record["instance_id"]):
                        return False
            else:
                # Status/existence evidence must concern the OLD bound instance.
                # Never exec or signal a replacement, even if it is stopped.
                if session:
                    await asyncio.wait_for(
                        session.spawn_settled.wait(), STREAM_SETTLE_TIMEOUT
                    )
                if not await self._incarnation_gone(runtime, record["instance_id"]):
                    return False
            await self.intent_store.set_state(record["connection_id"], "closed")
            if session:
                async with self._streams_guard:
                    if self._streams.get(session.connection_id) is session:
                        del self._streams[session.connection_id]
            return True
        except Exception:
            logger.exception(
                "managed_stream_close_unverified", connection_id=record["connection_id"]
            )
            return False

    @staticmethod
    async def _incarnation_gone(runtime: RuntimeBackend, instance_id: str) -> bool:
        """Accept only successful, explicit old-incarnation death evidence.

        Paused/suspended guests retain their processes. Exceptions and unknown
        status are not evidence. Runtime status implementations must distinguish
        those states from power-off and confirmed domain/container absence.
        """
        try:
            status = await runtime.get_workspace_status(instance_id)
            if status.instance_id == instance_id and status.status in {
                "stopped",
                "exited",
                "dead",
                "removed",
            }:
                return True
            return False
        except Exception:
            try:
                return await runtime.workspace_exists(instance_id) is False
            except Exception:
                return False

    async def confirm_workspace_ended(
        self,
        workspace_id: uuid.UUID,
        instance_id: str,
    ) -> bool:
        """Internal post-stop/remove hook; never expose as an untrusted RPC.

        Inspect the bound OLD runtime independently of current cache. A pending
        spawn must settle before death evidence is accepted; timeout retains all
        protective intents while a remote launch may still be in progress.
        Lifecycle must serialize stop/remove and resume with this hook.
        """
        if not self.intent_store:
            return True
        rows = await self.intent_store.list_unfinished(str(workspace_id), instance_id)
        try:
            sessions = [
                self._streams[r["connection_id"]]
                for r in rows
                if r["connection_id"] in self._streams
            ]
            for session in sessions:
                session.closed = True
                await asyncio.wait_for(
                    session.spawn_settled.wait(), STREAM_SETTLE_TIMEOUT
                )
            runtime = self._runtime or self._get_runtime(workspace_id)
            if rows and (
                runtime is None
                or not await self._incarnation_gone(runtime, instance_id)
            ):
                return False
            for session in sessions:
                if session.handle:
                    await session.runtime.process_detach(session.handle)
            await self.intent_store.finish_workspace(str(workspace_id), instance_id)
            async with self._streams_guard:
                for session in sessions:
                    if self._streams.get(session.connection_id) is session:
                        del self._streams[session.connection_id]
            return True
        except Exception:
            logger.exception(
                "workspace_stream_confirmation_unverified", instance_id=instance_id
            )
            return False

    async def close_owner_streams(self, lease_id: str) -> bool:
        """Fence and kill an owner's tracked and recovery intents, never adopt."""
        if self.intent_store is None:
            return not any(
                getattr(s, "owner", None) and s.owner["lease_id"] == lease_id
                for s in self._streams.values()
            )
        rows = await self.intent_store.owner_rows(lease_id)
        outcomes = await asyncio.gather(
            *(self.stream_close(r["connection_id"]) for r in rows)
        )
        return all(r["closed"] is True for r in outcomes)

    async def close_workspace_streams(
        self, workspace_id: uuid.UUID, *, reason: str = ""
    ) -> int:
        """Close every stream bound to *workspace_id*; return closed count."""
        managed = [
            s.connection_id
            for s in self._streams.values()
            if s.workspace_id == workspace_id and getattr(s, "owner", None)
        ]
        managed_closed = 0
        for connection_id in managed:
            result = await self.stream_close(connection_id)
            managed_closed += int(result["closed"])
        async with self._streams_guard:
            targets = [
                conn_id
                for conn_id, session in self._streams.items()
                if session.workspace_id == workspace_id
                and not getattr(session, "owner", None)
            ]
            sessions = [self._streams.pop(conn_id) for conn_id in targets]
        closed = managed_closed
        for session in sessions:
            session.closed = True
            if session.handle is None:
                continue
            try:
                await session.runtime.process_close(session.handle)
                closed += 1
            except Exception:
                logger.exception(
                    "workspace_stream_close_failed",
                    connection_id=session.connection_id,
                    reason=reason,
                )
        if targets:
            logger.info(
                "workspace_streams_closed",
                workspace_id=str(workspace_id),
                count=closed,
                reason=reason,
            )
        return closed

    async def close_all_streams(self, *, reason: str = "") -> int:
        """Close every tracked stream (shutdown/disconnect path)."""
        managed = [
            s.connection_id for s in self._streams.values() if getattr(s, "owner", None)
        ]
        managed_closed = 0
        for connection_id in managed:
            result = await self.stream_close(connection_id)
            managed_closed += int(result["closed"])
        async with self._streams_guard:
            sessions = [
                s for s in self._streams.values() if not getattr(s, "owner", None)
            ]
            for session in sessions:
                self._streams.pop(session.connection_id)
        closed = managed_closed
        for session in sessions:
            session.closed = True
            if session.handle is None:
                continue
            try:
                await session.runtime.process_close(session.handle)
                closed += 1
            except Exception:
                logger.exception(
                    "stream_close_all_failed",
                    connection_id=session.connection_id,
                    reason=reason,
                )
        if sessions:
            logger.info("all_streams_closed", count=closed, reason=reason)
        return closed
