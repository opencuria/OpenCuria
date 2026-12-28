"""One desktop claim per agent run, shared by every managed desktop consumer."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import anyio
import structlog
from django.conf import settings

from apps.harness.access.base import ACCESSOR_FAILURES, WorkspaceAccessor
from apps.harness.access.guest import guest_of
from apps.harness.access.shielding import cleanup_rpc

from .desktop_leases import DesktopLease, DesktopRpc
from .recordings import is_valid_recording_path

log = structlog.get_logger(__name__)

#: Longest wait of one desktop action while a user controls the desktop.
USER_CONTROL_WAIT_SECONDS = 60.0
_USER_CONTROL_POLL_SECONDS = 1.0
#: How long a connected runner may take to name its binding.
_BINDING_SECONDS = 60.0
USER_CONTROL_MESSAGE = (
    "The user has control of the desktop. Wait for them to give it back: "
    "call the tool again later, and meanwhile use tools that need no desktop."
)


class DesktopBusyError(RuntimeError):
    """A different agent currently owns desktop input."""


class DesktopUserControlError(DesktopBusyError):
    """A user controls the desktop; agent input waits until they give it back."""


async def runner_binding(accessor: WorkspaceAccessor) -> dict[str, Any]:
    """Return the runner's desktop binding; claims and starts nothing.

    A run starts with it, so it waits as long as a runner may be away.
    """
    patience = _BINDING_SECONDS + settings.RUNNER_RECONNECT_GRACE_SECONDS
    binding = await accessor.desktop_action("binding", {}, patience)
    if not binding.get("ok"):
        raise RuntimeError("Runner desktop binding is unavailable")
    return binding


@dataclass
class InputTurn:
    """What users did to the desktop around one exclusive agent operation.

    ``user_operated``: a user controlled the desktop since this agent's
    previous operation, so its picture of the desktop is stale.
    ``preempted``: a user took control during the operation, so its
    observation must not reach the model (they may have typed a password).
    """

    user_operated: bool = False
    preempted: bool = False


class AgentDesktop:
    """Serialize activation, input and stop without owning the agent's processes.

    One durable lease owns all desktop MCP streams throughout the run, or, for
    a chat's kept Computer Use host, across its runs (see :meth:`detach`). Stop
    releases only activation, with monotonic revisions fencing delayed actions.
    Final release/expiry closes those streams before dropping protective ownership.
    """

    def __init__(
        self,
        accessor: DesktopRpc,
        owner_id: str,
        on_failure: Callable[[], None] | None = None,
        *,
        kind: str = "computeruse",
    ) -> None:
        self.accessor = accessor
        self.owner_id = owner_id
        self.kind = kind
        self._on_failure = on_failure
        self.lease: DesktopLease | None = None
        self.binding: dict[str, Any] = {}
        self._lock = asyncio.Lock()
        self._closed = False
        self.before_stop: list[Callable[[], Awaitable[None]]] = []
        self.recording_paths: list[str] = []
        #: Directory name of recordings; the runner run id stays ``owner_id``.
        self.recording_owner = owner_id
        self._recording_path = ""
        self._recording_confirmed = False
        #: User takeovers seen at this agent's latest operation.
        self._user_generation: int | None = None
        #: The agent waited for a user since its latest operation.
        self._waited_for_user = False

    @property
    def environment(self) -> dict[str, str]:
        """Address the runner binding even while its display is inactive.

        Guests without an X11 desktop need no environment.
        """
        return guest_of(self.accessor).desktop_environment(self.binding)

    async def prepare(self) -> None:
        """Reserve a binding without starting the desktop."""
        async with self._lock:
            await self._reserve()

    async def _reserve(self) -> DesktopLease:
        if self._closed:
            raise RuntimeError("Agent desktop is closed")
        if self.lease is not None:
            self.lease.check_health()
            return self.lease
        lease = DesktopLease(
            self.accessor,
            kind=self.kind,
            owner_id=self.owner_id,
            on_failure=self._on_failure,
        )
        self.lease = lease
        self.binding = dict(await lease.reserve())
        return lease

    async def _start(self) -> DesktopLease:
        lease = await self._reserve()
        # Revalidate readiness even if this run already holds the display.
        await lease.hold(refresh=True)
        self.binding.update(lease.binding)
        return lease

    def _reserved(self) -> DesktopLease:
        """Return the lease of a desktop that recorded under the operation lock."""
        if self.lease is None:
            raise RuntimeError("Agent desktop holds no lease")
        return self.lease

    async def _status(self) -> dict[str, Any]:
        if self._closed or self.lease is None:
            raise RuntimeError("Agent desktop is closed")
        result = await self.accessor.desktop_action(
            "lease_status", {**self.lease.claim(), "probe": True}
        )
        if not result.get("ok") or result.get("epoch") != self.binding["epoch"]:
            raise RuntimeError("Agent desktop status is unavailable or stale")
        protective = bool(result.get("lease_activated"))
        own = protective and bool(result.get("lease_live"))
        count = int(result.get("holder_count", 0))
        active = bool(result.get("active"))
        return {
            "active": active,
            "own_claim": own,
            "own_claim_state": result["lease_state"],
            "other_claim_count": max(0, count - int(protective)),
            "held_by_others": count > int(protective),
            "needs_start": not (own and result["lease_state"] == "held" and active),
            **self.environment,
        }

    async def action(self, action: str) -> dict[str, Any]:
        """Start, stop or observe this run's claim under the shared operation lock."""
        async with self._lock:
            if self._closed:
                raise RuntimeError("Agent desktop is closed")
            if action == "start":
                await self._start()
            elif action == "stop":
                await self._stop()
            elif action != "status":
                raise ValueError("Unknown desktop action")
            return await self._status()

    async def _input_status(self) -> dict[str, Any]:
        return await self.accessor.desktop_action("input_status", {})

    def _saw_user(self, generation: object) -> bool:
        """Record the user takeover count; return whether it grew since last time."""
        if not isinstance(generation, int) or isinstance(generation, bool):
            return False
        previous, self._user_generation = self._user_generation, generation
        return previous is not None and generation > previous

    async def wait_while_user_controls(self) -> None:
        """Wait (bounded) while a user controls the desktop.

        Raises:
            DesktopUserControlError: The user still has control after
                :data:`USER_CONTROL_WAIT_SECONDS`.
        """
        deadline = time.monotonic() + USER_CONTROL_WAIT_SECONDS
        while (await self._input_status()).get("user_control") is True:
            self._waited_for_user = True
            if time.monotonic() >= deadline:
                raise DesktopUserControlError(USER_CONTROL_MESSAGE)
            await asyncio.sleep(_USER_CONTROL_POLL_SECONDS)

    async def await_user_turn(self) -> None:
        """Start the desktop and wait until a user took control and gave it back.

        Callers bound the wait; it has no limit of its own.
        """
        async with self._lock:
            if self._closed:
                raise RuntimeError("Agent desktop is closed")
            await self._start()
        status = await self._input_status()
        start = int(status.get("user_generation") or 0)
        taken = bool(status.get("user_control"))
        while True:
            await asyncio.sleep(_USER_CONTROL_POLL_SECONDS)
            status = await self._input_status()
            generation = int(status.get("user_generation") or 0)
            taken = taken or generation > start or bool(status.get("user_control"))
            if taken and not status.get("user_control"):
                # The answer tells the agent to observe again: no second hint.
                self._user_generation = generation
                self._waited_for_user = False
                return

    @asynccontextmanager
    async def operation(
        self, *, exclusive_input: bool
    ) -> AsyncGenerator[InputTurn, None]:
        """Keep stop and same-agent desktop calls out of an in-flight operation.

        The yielded :class:`InputTurn` is complete once the block exited.
        """
        turn = InputTurn()
        async with self._lock:
            lease = await self._start()
            owns_input = False
            try:
                if exclusive_input:
                    try:
                        result = await self.accessor.desktop_action(
                            "input_acquire", lease.claim()
                        )
                    except BaseException:
                        # An uncertain acquire may arrive after cancellation.
                        # Ending the owner fences it, unlike a best-effort unlock.
                        await cleanup_rpc(lease.aclose())
                        raise
                    if not result.get("ok"):
                        if not result.get("busy"):
                            await cleanup_rpc(lease.aclose())
                            raise RuntimeError("Desktop input acquisition was rejected")
                        if result.get("user_control"):
                            raise DesktopUserControlError(USER_CONTROL_MESSAGE)
                        raise DesktopBusyError("Workspace desktop is busy; retry later")
                    owns_input = True
                    saw_user = self._saw_user(result.get("user_generation"))
                    turn.user_operated = saw_user or self._waited_for_user
                    self._waited_for_user = False
                    self.binding.update(result)
                yield turn
            finally:
                if owns_input and not lease.closed:
                    try:
                        released = await cleanup_rpc(
                            self.accessor.desktop_action("input_release", lease.claim())
                        )
                        if not released.get("ok"):
                            raise RuntimeError("Desktop input release is unconfirmed")
                        turn.preempted = released.get("owned") is False
                    except BaseException:
                        await cleanup_rpc(lease.aclose())
                        raise

    async def record(self) -> None:
        """Start one recording segment while the caller holds the operation lock."""
        if self._recording_path:
            if not self._recording_confirmed:
                raise RuntimeError(
                    "Recording start is unconfirmed; stop before retrying"
                )
            return
        lease = self._reserved()
        self._recording_path = (
            f"/workspace/.opencuria/computeruse/{self.recording_owner}/{uuid4()}.mp4"
        )
        result = await self.accessor.desktop_action(
            "record_start",
            {
                **lease.owner,
                "run_id": self.owner_id,
                "path": self._recording_path,
            },
        )
        path = result.get("path", "")
        if (
            not result.get("ok")
            or not is_valid_recording_path(path)
            or path != self._recording_path
        ):
            raise RuntimeError("Invalid recording result returned by runner")
        self._recording_confirmed = True

    async def _finish_recording(self) -> None:
        if not self._recording_path:
            return
        result = await self.accessor.desktop_action(
            "record_stop", {**self._reserved().owner, "run_id": self.owner_id}
        )
        if not result.get("ok"):
            raise RuntimeError("Desktop recording finalization is unconfirmed")
        if self._recording_confirmed:
            self.recording_paths.append(self._recording_path)
        self._recording_path = ""
        self._recording_confirmed = False

    async def _stop(self) -> None:
        # RPC-only cleanup is shielded; an interrupted stop must still fence
        # delayed activation. Do not move SDK transport teardown to another task.
        with anyio.CancelScope(shield=True):
            for callback in self.before_stop:
                await callback()
            await self._finish_recording()
            if self.lease is not None:
                await self.lease.unhold()

    async def finish(self) -> list[str]:
        """Finalize recording without releasing the display before MCP teardown.

        A runner that is away must not cost a finished run its answer: the
        recording stays open for the next call, at the latest the teardown's.
        """
        async with self._lock:
            try:
                await self._finish_recording()
            except ACCESSOR_FAILURES:
                log.warning(
                    "desktop_recording_unfinished", exc_info=True, secret_safe=True
                )
            return list(self.recording_paths)

    def begin_run(self, recording_owner: str) -> None:
        """Scope recordings of a kept desktop to the run that now uses it."""
        self.recording_paths = []
        self.recording_owner = recording_owner

    async def detach(self) -> None:
        """End a run's recording and display claim, keeping the lease reserved.

        The runner may stop the display when no other holder remains, exactly
        as a final release would; the reservation keeps the MCP streams alive.
        """
        with anyio.CancelScope(shield=True):
            async with self._lock:
                if self._closed or self.lease is None:
                    return
                await self._finish_recording()
                await self.lease.unhold()

    async def aclose(self) -> None:
        """Fence queued calls, then release only this run's claim."""
        self._closed = True
        with anyio.CancelScope(shield=True):
            async with self._lock:
                try:
                    await self._finish_recording()
                finally:
                    if self.lease is not None:
                        await self.lease.aclose()
