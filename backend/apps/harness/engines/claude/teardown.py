"""Release the Claude CLI process and close projection state on run exit."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from typing import Any

import structlog

log = structlog.get_logger(__name__)

CANCEL_CLEANUP_TIMEOUT_S = 3.0


class ClaudeRunTeardown:
    """CLI disconnect, lease release and bounded cancel cleanup."""

    async def _close_run_process(
        self,
        client: Any,
        transport: Any,
        lease: Any,
        run_error: BaseException | None,
    ) -> tuple[BaseException | None, bool]:
        """Disconnect the CLI and release the desktop lease.

        Returns the cleanup error and whether the lease was released. A
        cancellation during lease release is swallowed only while a run error
        is already propagating.
        """
        close_error: BaseException | None = None
        owner_released = False
        try:
            if client is not None:
                try:
                    await self._disconnect_client(client)
                except TimeoutError as exc:
                    log.warning("claude_client_disconnect_timeout")
                    close_error = exc
                    if transport is not None:
                        try:
                            await transport.close()
                        except Exception as transport_exc:
                            close_error = transport_exc
                except asyncio.CancelledError:
                    if transport is not None:
                        try:
                            await asyncio.shield(transport.close())
                        except BaseException:
                            pass
                    raise
                except Exception as exc:
                    log.warning(
                        "claude_client_disconnect_failed", error=type(exc).__name__
                    )
                    close_error = exc
                    if transport is not None:
                        try:
                            await transport.close()
                        except Exception as transport_exc:
                            close_error = transport_exc
        finally:
            if lease is not None:
                try:
                    await asyncio.shield(lease.aclose())
                    owner_released = True
                    await asyncio.shield(self._notify_owner(lease, "released"))
                except asyncio.CancelledError:
                    try:
                        await asyncio.shield(lease.aclose())
                        owner_released = True
                        await asyncio.shield(self._notify_owner(lease, "released"))
                    except BaseException as close_exc:
                        close_error = close_error or close_exc
                    if run_error is None:
                        raise
                except Exception as exc:
                    log.warning(
                        "claude_agent_lease_close_failed", error=type(exc).__name__
                    )
                    close_error = exc
                    try:
                        await asyncio.shield(self._notify_owner(lease, "closing"))
                    except Exception:
                        pass
        return close_error, owner_released

    async def _shield_cancelled_cleanup(self, client: Any) -> None:
        """Bound cleanup, tolerating repeated cancellation without blocking teardown."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + CANCEL_CLEANUP_TIMEOUT_S
        cleanup_task: asyncio.Task[None] | None = None

        async def cleanup() -> None:
            async def bounded(
                awaitable: Awaitable[Any], *, reserve: float = 0.0
            ) -> None:
                remaining = deadline - loop.time() - reserve
                if remaining <= 0:
                    if asyncio.iscoroutine(awaitable):
                        awaitable.close()
                    return
                operation = asyncio.create_task(awaitable)
                try:
                    done, _pending = await asyncio.wait({operation}, timeout=remaining)
                    if operation in done:
                        operation.result()
                        return
                except (asyncio.CancelledError, Exception):
                    pass
                if not operation.done():
                    operation.cancel()
                    operation.add_done_callback(
                        lambda task: task.exception() if not task.cancelled() else None
                    )
                    reap_time = min(0.02, max(0.0, deadline - loop.time()))
                    if reap_time:
                        await asyncio.wait({operation}, timeout=reap_time)

            budget = CANCEL_CLEANUP_TIMEOUT_S
            if client is not None:
                await bounded(client.interrupt(), reserve=budget * 0.85)
            await bounded(self._flush_stream_redactors(), reserve=budget * 0.6)
            await bounded(
                self._finalize_abandoned_tools("Claude run was cancelled"),
                reserve=budget * 0.4,
            )
            # Preserve the cancellation signal even if a step-finish observer
            # stalls; step closure remains a bounded best-effort terminal event.
            await bounded(
                self._send({"type": "aborted", "reason": "cancelled"}),
                reserve=budget * 0.2,
            )
            for scope, state in list(self._step_states.items()):
                if state.started:
                    await bounded(self._finish_step(scope, flush_redactors=False))

        cleanup_task = asyncio.create_task(cleanup())
        while not cleanup_task.done() and loop.time() < deadline:
            try:
                await asyncio.wait_for(
                    asyncio.shield(cleanup_task),
                    timeout=max(0.0, deadline - loop.time()),
                )
            except (asyncio.TimeoutError, asyncio.CancelledError):
                continue
        if not cleanup_task.done():
            cleanup_task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(cleanup_task), timeout=0.01)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass
            # Don't await cleanup indefinitely: the run's finally block must
            # retain control so transport and lease release can proceed.
            cleanup_task.add_done_callback(
                lambda task: task.exception() if not task.cancelled() else None
            )

    async def _disconnect_client(self, client: Any) -> None:
        """Disconnect in the same asyncio task that connected the SDK client."""
        import anyio

        with anyio.CancelScope(shield=True):
            await client.disconnect()
