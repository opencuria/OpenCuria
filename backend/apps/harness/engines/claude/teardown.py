"""See how a Claude turn ends, release its process and close projection state."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Coroutine, Mapping
from typing import Any

import anyio
import structlog
from claude_agent_sdk import ClaudeSDKClient
from typing_extensions import override

from apps.harness.computer_use.desktop_leases import DesktopLease
from apps.harness.engines.shared.tasks import insist

from .engine_base import ClaudeEngineBase
from .transport import ClaudeWorkspaceTransport

log = structlog.get_logger(__name__)

CANCEL_CLEANUP_TIMEOUT_S = 4.0


def _retrieve_result(task: asyncio.Task[Any]) -> None:
    """Mark an abandoned task's outcome as retrieved (no unretrieved warning)."""
    if not task.cancelled():
        task.exception()


class ClaudeRunTeardown(ClaudeEngineBase):
    """End of the turn, CLI disconnect, lease release and bounded cancel cleanup."""

    @override
    def _observe_end(self, frame: Mapping[str, Any]) -> None:
        kind = frame.get("type")
        if kind in {"assistant", "stream_event"}:
            # A background task may wake the agent after the result.
            self._over.clear()
        elif kind == "result":
            if frame.get("startup_failure_reason") == "resume_target_not_found":
                self._refused = True
            else:
                self._over.set()

    async def _close_run_process(
        self,
        client: ClaudeSDKClient | None,
        transport: ClaudeWorkspaceTransport | None,
        lease: DesktopLease | None,
        run_error: BaseException | None,
    ) -> BaseException | None:
        """Disconnect the CLI and release the desktop lease.

        Returns the cleanup error. A cancellation during lease release is
        swallowed only while a run error is already propagating.
        """
        close_error: BaseException | None = None
        try:
            if client is not None:
                close_error = await self._disconnect_or_close(client, transport)
        finally:
            if lease is not None:
                close_error = await self._release_lease(lease, run_error, close_error)
        return close_error

    async def _disconnect_or_close(
        self, client: ClaudeSDKClient, transport: ClaudeWorkspaceTransport | None
    ) -> BaseException | None:
        """Disconnect the client; close the transport directly if that fails."""
        try:
            await self._disconnect_client(client)
        except TimeoutError as exc:
            log.warning("claude_client_disconnect_timeout")
            return await self._close_transport(transport) or exc
        except asyncio.CancelledError:
            if transport is not None:
                try:
                    await asyncio.shield(transport.close())
                except BaseException:
                    log.warning(
                        "claude_transport_close_failed", exc_info=True, secret_safe=True
                    )
            raise
        except Exception as exc:
            log.warning(
                "claude_client_disconnect_failed", exc_info=True, secret_safe=True
            )
            return await self._close_transport(transport) or exc
        return None

    @staticmethod
    async def _close_transport(
        transport: ClaudeWorkspaceTransport | None,
    ) -> Exception | None:
        """Close the transport; return its failure, if any."""
        if transport is None:
            return None
        try:
            await transport.close()
        except Exception as exc:
            log.warning(
                "claude_transport_close_failed", exc_info=True, secret_safe=True
            )
            return exc
        return None

    async def _release_lease(
        self,
        lease: DesktopLease,
        run_error: BaseException | None,
        close_error: BaseException | None,
    ) -> BaseException | None:
        """Release the agent lease and announce it; return the cleanup error."""
        try:
            await asyncio.shield(insist(lease.aclose))
            await asyncio.shield(self._notify_owner(lease, "released"))
        except asyncio.CancelledError:
            retry_error = await self._retry_lease_release(lease)
            close_error = close_error or retry_error
            if run_error is None:
                raise
        except Exception as exc:
            log.warning(
                "claude_agent_lease_close_failed", exc_info=True, secret_safe=True
            )
            try:
                await asyncio.shield(self._notify_owner(lease, "closing"))
            except Exception:
                log.warning(
                    "claude_agent_lease_notify_failed", exc_info=True, secret_safe=True
                )
            return exc
        return close_error

    async def _retry_lease_release(self, lease: DesktopLease) -> BaseException | None:
        """Release the lease once more after a cancellation interrupted it."""
        try:
            await asyncio.shield(insist(lease.aclose))
            await asyncio.shield(self._notify_owner(lease, "released"))
        except BaseException as exc:
            log.warning(
                "claude_agent_lease_close_failed", exc_info=True, secret_safe=True
            )
            return exc
        return None

    async def _shield_cancelled_cleanup(self, client: ClaudeSDKClient | None) -> None:
        """Bound cleanup, tolerating repeated cancellation without blocking teardown."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + CANCEL_CLEANUP_TIMEOUT_S
        cleanup_task = asyncio.create_task(self._cancel_cleanup(client, deadline))
        while not cleanup_task.done() and loop.time() < deadline:
            try:
                await asyncio.wait_for(
                    asyncio.shield(cleanup_task),
                    timeout=max(0.0, deadline - loop.time()),
                )
            except (TimeoutError, asyncio.CancelledError):
                continue
        if not cleanup_task.done():
            cleanup_task.cancel()
            with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                await asyncio.wait_for(asyncio.shield(cleanup_task), timeout=0.01)
            # Don't await cleanup indefinitely: the run's finally block must
            # retain control so transport and lease release can proceed.
            cleanup_task.add_done_callback(_retrieve_result)

    async def _cancel_cleanup(
        self, client: ClaudeSDKClient | None, deadline: float
    ) -> None:
        """Interrupt the CLI and close events, each step within its budget share."""
        budget = CANCEL_CLEANUP_TIMEOUT_S
        if client is not None:
            await self._bounded(
                self._interrupt(client), deadline, reserve=budget * 0.64
            )
        await self._bounded(
            self.flush_stream_redactors(), deadline, reserve=budget * 0.45
        )
        await self._bounded(
            self._finalize_abandoned_tools("Claude run was cancelled"),
            deadline,
            reserve=budget * 0.3,
        )
        # Preserve the cancellation signal even if a step-finish observer
        # stalls; step closure remains a bounded best-effort terminal event.
        await self._bounded(
            self._send({"type": "aborted", "reason": "cancelled"}),
            deadline,
            reserve=budget * 0.15,
        )
        for scope, state in list(self.step_states.items()):
            if state.started:
                await self._bounded(
                    self._finish_step(scope, flush_redactors=False), deadline
                )

    async def _interrupt(self, client: ClaudeSDKClient) -> None:
        """Interrupt the CLI and wait until it has written down how the turn ended."""
        await client.interrupt()
        await self._over.wait()

    @staticmethod
    async def _bounded(
        operation: Coroutine[Any, Any, object],
        deadline: float,
        *,
        reserve: float = 0.0,
    ) -> None:
        """Run *operation* until *deadline* minus *reserve*; abandon it after."""
        loop = asyncio.get_running_loop()
        remaining = deadline - loop.time() - reserve
        if remaining <= 0:
            operation.close()
            return
        task = asyncio.create_task(operation)
        try:
            done, _pending = await asyncio.wait({task}, timeout=remaining)
            if task in done:
                task.result()
                return
        except (asyncio.CancelledError, Exception):
            # Best effort: a failing or cancelled step must not stop the rest.
            log.debug(
                "claude_cancel_cleanup_step_failed", exc_info=True, secret_safe=True
            )
        if not task.done():
            task.cancel()
            task.add_done_callback(_retrieve_result)
            reap_time = min(0.02, max(0.0, deadline - loop.time()))
            if reap_time:
                await asyncio.wait({task}, timeout=reap_time)

    @staticmethod
    async def _disconnect_client(client: ClaudeSDKClient) -> None:
        """Disconnect in the same asyncio task that connected the SDK client."""
        with anyio.CancelScope(shield=True):
            await client.disconnect()
