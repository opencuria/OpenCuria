"""Run-scoped ownership of runner-managed desktop dependencies."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from typing import Any, Protocol
from uuid import uuid4

import structlog

from apps.harness.access.base import ACCESSOR_FAILURES
from apps.harness.access.shielding import cleanup_rpc

log = structlog.get_logger(__name__)

#: Seconds between the renewals of a lease, and before one is repeated.
RENEW_SECONDS = 45.0
RETRY_SECONDS = 5.0
#: How long to wait for its status: a runner that restarts is back by then, and it
#: keeps the lease and the processes that belong to it.
PROBE_SECONDS = 30.0
#: How long a runner keeps a lease without a renewal if it does not say so.
LEASE_TTL = 180.0


class DesktopRpc(Protocol):
    """Sends ``harness:desktop_action`` requests to the workspace's runner."""

    def desktop_action(
        self, action: str, args: dict[str, Any], /
    ) -> Awaitable[dict[str, Any]]:
        """Run *action* and return the runner result; raise on its ``error``."""
        ...


class DesktopLease:
    """Fresh, non-resurrectable lease for one connection or computer-use attempt."""

    def __init__(
        self,
        accessor: DesktopRpc,
        *,
        kind: str,
        owner_id: str | None = None,
        on_failure: Callable[[], None] | None = None,
    ) -> None:
        self.accessor = accessor
        self.kind = kind
        self.owner_id = owner_id or str(uuid4())
        self.lease_id = str(uuid4())
        self.epoch = ""
        self.binding: dict[str, Any] = {}
        self.attempted = False
        self.held = False
        self.activation_revision = 0
        self.healthy = True
        self.closed = False
        self._renew_task: asyncio.Task[None] | None = None
        self._on_failure = on_failure
        self._lifecycle_lock = asyncio.Lock()
        self._close_task: asyncio.Task[None] | None = None

    @property
    def owner(self) -> dict[str, str]:
        """Runner stream association, established before process spawn."""
        return {"lease_id": self.lease_id, "epoch": self.epoch}

    def claim(self) -> dict[str, Any]:
        """Identify this lease, its kind, owner and activation to the runner."""
        return {
            **self.owner,
            "kind": self.kind,
            "owner_id": self.owner_id,
            "revision": 1,
            "activation_revision": self.activation_revision,
        }

    async def _rpc(self, action: str, args: dict[str, Any]) -> dict[str, Any]:
        result = await self.accessor.desktop_action(action, args)
        if not result.get("ok"):
            raise RuntimeError(f"Desktop lease {action} rejected")
        return result

    async def reserve(self) -> dict[str, Any]:
        """Bind and reserve without starting the desktop, then renew while idle."""
        try:
            async with self._lifecycle_lock:
                if self.closed or self.attempted:
                    raise RuntimeError("Desktop lease cannot be recreated")
                self.binding = await self._rpc("binding", {})
                self.epoch = str(self.binding["epoch"])
                if self.closed:
                    raise RuntimeError("Desktop lease is closed")
                self.attempted = True
                result = await self._rpc("reserve", self.claim())
                if (
                    result.get("epoch") != self.epoch
                    or result.get("lease_state") != "reserved"
                ):
                    raise RuntimeError("Desktop lease reservation rejected")
                if self.closed:
                    raise RuntimeError("Desktop lease is closed")
                self._renew_task = asyncio.create_task(self._renew())
                return self.binding
        except BaseException:
            # Preserve the operation's original cancellation/error even when
            # the runner cannot yet confirm closure. A later close retries.
            try:
                await self.aclose()
            except BaseException:
                log.warning(
                    "desktop_lease_compensation_failed",
                    lease_id=self.lease_id,
                    exc_info=True,
                    secret_safe=True,
                )
            raise

    async def hold(self, *, refresh: bool = False) -> None:
        """Activate a reservation; failure interrupts owner, not SDK teardown."""
        try:
            async with self._lifecycle_lock:
                self.check_health()
                if self.held and not refresh:
                    return
                self.activation_revision += 1
                result = await self._rpc(
                    "hold",
                    {**self.claim(), "activation_revision": self.activation_revision},
                )
                if (
                    result.get("epoch") != self.epoch
                    or result.get("lease_state") != "held"
                ):
                    raise RuntimeError("Desktop lease activation rejected")
                self.check_health()
                self.binding.update(result)
                self.held = True
        except (TimeoutError, asyncio.CancelledError):
            # Nobody answered, as while the runner restarts for an update, or nobody
            # waited any longer. Only the renewal knows whether the lease ended.
            raise
        except BaseException:
            self.healthy = False
            if not self.closed and self._on_failure is not None:
                self._on_failure()
            raise

    async def unhold(self) -> None:
        """Release activation without ending ownership of MCP process streams."""
        async with self._lifecycle_lock:
            self.check_health()
            self.activation_revision += 1
            result = await self._rpc(
                "unhold",
                {**self.claim(), "activation_revision": self.activation_revision},
            )
            if (
                result.get("epoch") != self.epoch
                or result.get("lease_state") != "reserved"
            ):
                raise RuntimeError("Desktop deactivation is unconfirmed")
            self.binding.update(result)
            self.held = False

    def check_health(self) -> None:
        """Fail closed after renewal rejection or closure."""
        if self.closed or not self.healthy or not self.attempted:
            raise RuntimeError("Desktop lease is not healthy")

    async def probe(self) -> dict[str, Any]:
        """Ask the runner about the lease, also when it restarts for an update."""
        return await asyncio.wait_for(
            self.accessor.desktop_action("lease_status", self.claim()), PROBE_SECONDS
        )

    def _ttl(self) -> float:
        """Return how long the runner keeps the lease without a renewal."""
        ttl = self.binding.get("lease_ttl_seconds")
        return float(ttl) if isinstance(ttl, int | float) and ttl > 0 else LEASE_TTL

    async def _renew(self) -> None:
        """Renew until the lease ended at the runner or cannot be live any more.

        A renewal that fails for another reason (the runner, the API server or
        the database is away for a moment) is repeated and ends nothing.
        """
        clock = asyncio.get_running_loop().time
        expires_at = clock() + self._ttl()
        pause = RENEW_SECONDS
        reason = ""
        while not reason:
            await asyncio.sleep(pause)
            asked_at = clock()
            try:
                async with asyncio.timeout_at(expires_at):
                    renewed = await self._extend()
            except Exception:
                log.info(
                    "desktop_lease_renewal_repeated",
                    lease_id=self.lease_id,
                    exc_info=True,
                    secret_safe=True,
                )
                pause = RETRY_SECONDS
                if clock() >= expires_at:
                    reason = "expired"
                continue
            if renewed:
                expires_at = asked_at + self._ttl()
                pause = RENEW_SECONDS
            else:
                reason = "ended"
        self.healthy = False
        log.warning("desktop_lease_lost", lease_id=self.lease_id, reason=reason)
        if self._on_failure is not None:
            self._on_failure()

    async def _extend(self) -> bool:
        """Renew once; return False when the runner says that the lease ended.

        Raises:
            Exception: It was not renewed, but may still be live.
        """
        try:
            state = await self._rpc("renew", {**self.owner, "revision": 1})
        except TimeoutError:
            raise
        except ACCESSOR_FAILURES:
            # A refusal does not say why: ask about the lease itself.
            state = await self._rpc("lease_status", self.owner)
            if state.get("epoch") == self.epoch and state.get("lease_live") is True:
                raise
            return False
        return state.get("epoch") == self.epoch and (
            state.get("lease_state") in ("reserved", "held")
        )

    async def aclose(self) -> None:
        """Join serialized RPC-only closure; retry an unconfirmed close later.

        Mark closed before waiting on an in-flight lifecycle RPC so a late ACK
        cannot publish a renewal task. Runner release tombstones fence remote
        operations whose effects outlive cancellation of the local RPC.
        """
        self.closed = True
        if self._close_task is None or (self._close_task.done() and self.attempted):
            self._close_task = asyncio.create_task(self._close())
        await cleanup_rpc(self._close_task)

    async def _close(self) -> None:
        task, self._renew_task = self._renew_task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        async with self._lifecycle_lock:
            if self.attempted:
                result = await self._rpc("release", self.claim())
                if result.get("lease_state") not in ("released", "expired"):
                    raise RuntimeError("Desktop lease closure unverified")
                self.attempted = False
