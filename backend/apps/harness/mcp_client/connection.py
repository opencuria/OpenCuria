"""Per-server MCP connections: discovery, tools, and normalized calls.

One :class:`McpServerConnection` owns exactly one SDK
:class:`~mcp.client.session.ClientSession` for one plugin MCP server
within one harness run. Discovery paginates ``list_tools`` (cursor,
duplicate guard, caps); tool calls are serialized per server with an
``anyio.Lock`` while different servers run in parallel.

A server-level failure never takes down the run: the server is skipped
and a structured health warning is logged; only missing *required*
credentials fail the run before any provider call (configured in
:mod:`apps.plugins.services.runtime`).
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import anyio
import structlog
from mcp.client.session import ClientSession

from apps.harness.access.guest import guest_of
from apps.harness.access.shielding import cleanup_rpc
from apps.harness.computer_use.desktop import AgentDesktop, DesktopBusyError
from apps.harness.computer_use.desktop_leases import DesktopLease
from apps.harness.tools.base import ToolError, ToolResult

from .builtin import ApprovalCheck
from .discovery import (
    DiscoveredMcpTool,
    McpServerHealthError,
    describe_tools,
    discover_tools,
)
from .results import normalize_call_result
from .stdio import accessor_diagnostics, accessor_stderr_excerpt
from .transports import McpTransports

log = structlog.get_logger(__name__)


def _first_leaf(exc: BaseException) -> BaseException:
    """Return the first actionable leaf of a (nested) exception group."""
    nested = getattr(exc, "exceptions", None)
    while isinstance(nested, tuple) and nested:
        leaves = [
            item for item in nested if not isinstance(item, asyncio.CancelledError)
        ]
        exc = (leaves or list(nested))[0]
        nested = getattr(exc, "exceptions", None)
    return exc


def _exc_note(exc: BaseException) -> str:
    """Bounded single-line note (type + first message line) for logs."""
    text = str(exc).strip()
    detail = text.splitlines()[0][:200] if text else ""
    return type(exc).__name__ + (f": {detail}" if detail else "")


def _owner_cancelled() -> bool:
    """True while the current task has a pending external cancellation."""
    task = asyncio.current_task()
    return task is not None and bool(task.cancelling())


@dataclass
class McpServerConnection(McpTransports):
    """One live MCP server connection for one harness run.

    A chat's Computer Use connection is kept across runs by
    :mod:`apps.harness.mcp_client.session_host`; :meth:`begin_run` rebinds it.
    ``env``/``headers`` hold *rendered* plaintext secrets for this run:
    they are ``repr=False`` so connection reprs in logs, tracebacks, or
    health payloads never carry credential material.
    """

    plugin_id: Any
    plugin_slug: str
    plugin_name: str
    server_id: Any
    server_slug: str
    server_name: str
    transport: str
    command: list[str]
    cwd: str
    url: str = ""
    env: dict[str, str] = field(default_factory=dict, repr=False)
    headers: dict[str, str] = field(default_factory=dict, repr=False)
    oauth_credential_id: Any = field(default=None, repr=False)
    oauth_service_id: Any = field(default=None, repr=False)
    #: Run scope; the ``builtin`` transport binds its server to it.
    workspace_id: Any = None
    organization_id: Any = None
    startup_timeout_seconds: float = 30.0
    request_timeout_seconds: float = 60.0
    tool_policy: dict[str, Any] = field(default_factory=dict)
    run_context: dict[str, Any] = field(default_factory=dict, repr=False)
    tools: list[DiscoveredMcpTool] = field(default_factory=list)
    healthy: bool = True
    harness_tools: list[Any] = field(default_factory=list)

    desktop_lease: DesktopLease | None = field(default=None, repr=False)
    agent_desktop: AgentDesktop | None = field(default=None, repr=False)
    desktop_activation: str = "server_start"

    _stack: AsyncExitStack | None = None
    _session: ClientSession | None = None
    #: The built-in server's approval policy (other servers have none).
    _approval_check: ApprovalCheck | None = field(default=None, repr=False)
    _lock: Any = None
    _closed: bool = False
    _accessor: Any = field(default=None, repr=False)
    _turn_ended: bool = False
    #: The run's terminal "Stop" was sent; it fences the turn even after an
    #: earlier interrupt notification.
    _turn_stopped: bool = False
    _recording_path: str = ""
    recording_path: str = ""
    _finished: bool = False

    @property
    def desc(self) -> str:
        return f"{self.plugin_slug}/{self.server_slug}"

    async def approval_reason(self, tool: str, arguments: dict[str, Any]) -> str | None:
        """Why calling *tool* with *arguments* needs the user's approval, if so.

        Only the built-in server declares approvals; a failing check fails
        closed and asks.
        """
        if self._approval_check is None:
            return None
        try:
            return await self._approval_check(tool, dict(arguments))
        except Exception:
            log.warning("mcp_approval_check_failed", server=self.desc, tool=tool)
            return "OpenCuria could not check this call"

    async def open(self, accessor: Any) -> list[DiscoveredMcpTool]:
        """Open the transport, initialize the session, discover tools.

        Startup is bounded by ``fail_after``: an outer timeout raises a
        health error (server skipped) while ``CancelledError`` from an
        abort propagates untouched (never converted to a health error).

        The timeout scope is the *innermost* entry of the connection's
        exit stack and is disarmed (``deadline = inf``) on successful
        startup: the SDK session's task group pushes its own cancel
        scope inside the timeout scope when it is entered. Until it is
        closed (LIFO, at ``aclose``) the timeout scope is therefore not
        the task's current scope, and exiting its ``with`` block in the
        success path would raise ``RuntimeError: ... cancel scope`` —
        exactly the error masking seen in production. The stack closes in
        reverse entry order, so closing restores a strictly nested
        unwind (session task group, then transport, then timeout).
        """
        if self._lock is None:
            self._lock = anyio.Lock()
        self._accessor = accessor
        stack = AsyncExitStack()
        timeout = float(self.startup_timeout_seconds or 30.0)
        log.info(
            "mcp_server_open",
            server=self.desc,
            transport=(self.transport or "").strip().lower(),
            timeout_s=timeout,
        )
        startup_ok = False
        scope = stack.enter_context(anyio.fail_after(timeout))
        try:
            try:
                if self.desktop_lease is not None:
                    binding = (
                        self.agent_desktop.binding
                        if self.agent_desktop is not None
                        else await self.desktop_lease.reserve()
                    )
                    self.env.update(guest_of(accessor).desktop_environment(binding))
                    if self.desktop_activation == "server_start":
                        if self.agent_desktop is not None:
                            await self.agent_desktop.action("start")
                        else:
                            await self.desktop_lease.hold()
                await self._open_transport(stack, accessor)
                await self._open_session(stack)
                await self._discover()
                startup_ok = True
            except BaseException as exc:
                # Pass the active exception through the nested scopes in LIFO
                # order. fail_after must see its own cancellation to turn it
                # into TimeoutError; aclose() would lose that exception state.
                cancelled = isinstance(exc, asyncio.CancelledError)
                try:
                    suppressed = await stack.__aexit__(
                        type(exc), exc, exc.__traceback__
                    )
                except TimeoutError:
                    # The startup deadline is converted to a health error below.
                    raise
                except Exception as close_exc:
                    # SDK task groups may wrap the original health error in an
                    # ExceptionGroup. Keep the actionable startup failure, as
                    # before, while logging unexpected teardown failures.
                    cause = _first_leaf(close_exc)
                    log.warning(
                        "mcp_server_open_close_failed",
                        server=self.desc,
                        error=f"{type(close_exc).__name__}",
                        cause=_exc_note(cause),
                    )
                    if cancelled and not _owner_cancelled():
                        # A failed SDK child cancelled this task through the
                        # SDK's own (now exited) scope. That is a server
                        # failure, never an abort of the run.
                        raise McpServerHealthError(
                            f"MCP server {self.desc} startup failed "
                            f"({type(cause).__name__})"
                        ) from cause
                    raise exc
                if cancelled and not _owner_cancelled():
                    raise McpServerHealthError(
                        f"MCP server {self.desc} startup was interrupted"
                    ) from exc
                if not suppressed:
                    raise
        except TimeoutError as exc:
            log.warning(
                "mcp_server_open_timeout",
                server=self.desc,
                timeout_s=timeout,
                diagnostics=accessor_diagnostics(accessor),
            )
            raise McpServerHealthError(
                f"MCP server {self.desc} startup timed out after {timeout}s"
            ) from exc
        except McpServerHealthError as exc:
            # Startup failure (transport/initialize/discovery): log phase
            # + secret-free stream diagnostics + sanitized stderr tail so
            # the next failure is diagnosable from this one line + the
            # chained traceback (kept via ``exc_info`` in _record_skip).
            log.warning(
                "mcp_server_open_failed",
                server=self.desc,
                error=str(exc),
                diagnostics=accessor_diagnostics(accessor),
                stderr_excerpt=accessor_stderr_excerpt(accessor),
            )
            raise
        finally:
            if (
                not startup_ok
                and self.desktop_lease is not None
                and self.agent_desktop is None
            ):
                try:
                    await self.desktop_lease.aclose()
                except BaseException:
                    log.warning("mcp_desktop_compensation_failed", server=self.desc)
        # Startup succeeded: disarm the timeout for the connection's
        # lifetime. The scope is still exited by the stack (last, after
        # the session/transport) exactly once in ``aclose``.
        scope.deadline = math.inf
        self._stack = stack
        log.info(
            "mcp_server_open_ok",
            server=self.desc,
            tools=len(self.tools),
        )
        return list(self.tools)

    async def _open_session(self, stack: AsyncExitStack) -> None:
        """Enter ``ClientSession`` and run ``initialize``."""
        session = ClientSession(
            self._read,
            self._write,
            read_timeout_seconds=timedelta(
                seconds=float(self.request_timeout_seconds or 60.0)
            ),
        )
        await stack.enter_async_context(session)
        try:
            await session.initialize()
        except McpServerHealthError:
            raise
        except Exception as exc:
            from apps.credentials.exceptions import McpOAuthUnauthorizedError

            if isinstance(exc, McpOAuthUnauthorizedError):
                raise McpServerHealthError(
                    "MCP OAuth authorization failed; reconnect required"
                ) from None
            raise McpServerHealthError(
                f"MCP server {self.desc} initialize failed"
            ) from exc
        self._session = session

    async def _discover(self) -> None:
        """Discover tools into :attr:`tools` (health error on invalid)."""
        assert self._session is not None
        try:
            raw_tools = await discover_tools(self._session, server_desc=self.desc)
        except McpServerHealthError:
            raise
        except Exception as exc:
            raise McpServerHealthError(f"MCP discovery failed for {self.desc}") from exc
        self.tools = describe_tools(
            raw_tools,
            plugin_slug=self.plugin_slug,
            plugin_name=self.plugin_name,
            server_slug=self.server_slug,
            server_name=self.server_name,
        )

    def model_tools(self) -> list[DiscoveredMcpTool]:
        """Filter model exposure independently from internal tool discovery."""
        exposed = self.tool_policy.get("exposed_tools")
        internal = set(self.tool_policy.get("internal_tools", []))
        available = {tool.name for tool in self.tools}
        if self.plugin_slug == "computer-use" and self.server_slug == "cua_repl":
            # This control-plane tool is implemented by the backend, not the
            # pinned CUA workspace artifact. It still obeys plugin exposure.
            available.add("desktop")
        declared = set(exposed or []) | internal
        if not declared <= available:
            raise McpServerHealthError(
                "Configured MCP tools are missing from discovery"
            )
        return [
            tool
            for tool in self.tools
            if tool.name not in internal and (exposed is None or tool.name in exposed)
        ]

    def _request_meta(self) -> dict[str, Any] | None:
        if not self.tool_policy.get("on_run_end"):
            return None
        binding = (
            self.agent_desktop.binding
            if self.agent_desktop is not None
            else self.desktop_lease.binding
            if self.desktop_lease
            else {}
        )
        context = {
            **self.run_context,
            **{
                key: binding[key]
                for key in (
                    "display",
                    "xauthority",
                    "epoch",
                    "generation",
                    "input_generation",
                    "dbus_session_bus_address",
                )
                if key in binding
            },
        }
        return {"opencuria/context": context}

    def begin_run(self, run_context: dict[str, Any]) -> None:
        """Bind a kept connection to the next run of its chat."""
        self.run_context = dict(run_context)
        self._turn_ended = False
        self._turn_stopped = False
        self._finished = False
        self._recording_path = ""
        self.recording_path = ""

    async def check_alive(self, timeout: float = 5.0) -> bool:
        """Confirm the server still answers an MCP ping, bypassing the call lock."""
        session = self._session
        if session is None or self._closed or not self.healthy:
            return False
        try:
            await asyncio.wait_for(session.send_ping(), timeout)
        except asyncio.CancelledError:
            raise
        except Exception:
            return False
        return True

    async def notify_turn_ended(self, reason: str = "Stop") -> None:
        """Send a bounded control request without waiting on the execution lock.

        ``Stop`` ends the run's turn (fenced by the server, state kept) and is
        sent once per run; ``Interrupt`` and ``DesktopStop`` only cancel the
        active execution and are sent once per desktop operation.
        """
        name = self.tool_policy.get("on_run_end")
        if not name or self._session is None or not self.healthy:
            return
        if reason == "Stop":
            if self._turn_stopped:
                return
            self._turn_stopped = True
        elif self._turn_ended:
            return
        self._turn_ended = True
        try:
            result = await asyncio.wait_for(
                self._session.call_tool(
                    name,
                    {
                        "session_id": self.run_context.get("session_id", ""),
                        "turn_id": self.run_context.get("turn_id", ""),
                        "hook_event_name": reason,
                    },
                    meta=self._request_meta(),
                    read_timeout_seconds=timedelta(seconds=5),
                ),
                5,
            )
            normalize_call_result(result)
        except Exception:
            self.healthy = False
            log.warning("mcp_lifecycle_unconfirmed", server=self.desc)

    async def _prepare_desktop(self, original_name: str) -> bool:
        """Activate only operational tools and acquire their input ownership."""
        lease = self.desktop_lease
        required = self.tool_policy.get("desktop_tools")
        if lease is None or (required is not None and original_name not in required):
            return False
        lease.check_health()
        await lease.hold()
        if (
            self.tool_policy.get("desktop_kind") == "computeruse"
            and self.run_context.get("enable_recording")
            and not self._recording_path
        ):
            result = await self._accessor.desktop_action(
                "record_start", {"run_id": lease.owner_id, **lease.owner}
            )
            from apps.harness.computer_use.recordings import is_valid_recording_path

            path = result.get("path", "")
            if not is_valid_recording_path(path):
                raise ToolError(
                    "Invalid recording path returned by runner", tool=self.desc
                )
            self._recording_path = path
        if self.tool_policy.get("exclusive_input"):
            binding = await self._accessor.desktop_action(
                "input_acquire", lease.claim()
            )
            if not binding.get("ok"):
                raise ToolError("Workspace desktop is busy", tool=self.desc)
            lease.binding.update(binding)
            return True
        return False

    async def stop_desktop_work(self) -> None:
        """Confirm the worker stopped before allowing activation to be released."""
        await self.notify_turn_ended("DesktopStop")
        if not self.healthy:
            if self.desktop_lease is not None:
                await cleanup_rpc(self.desktop_lease.aclose())
            raise RuntimeError("Desktop worker stop could not be confirmed")

    @asynccontextmanager
    async def _desktop_operation(self, original_name: str) -> AsyncIterator[None]:
        """Share activation and serialization across this agent's MCP servers."""
        required = self.tool_policy.get("desktop_tools")
        desktop = self.agent_desktop
        if desktop is None or (required is not None and original_name not in required):
            yield
            return
        async with desktop.operation(
            exclusive_input=bool(self.tool_policy.get("exclusive_input"))
        ):
            if self.tool_policy.get(
                "desktop_kind"
            ) == "computeruse" and self.run_context.get("enable_recording"):
                await desktop.record()
            self._turn_ended = False
            try:
                yield
            except BaseException:
                # Fence late native work before releasing the shared input owner.
                await cleanup_rpc(self.notify_turn_ended("Interrupt"))
                if not self.healthy and self.desktop_lease is not None:
                    await cleanup_rpc(self.desktop_lease.aclose())
                raise

    async def call_tool(self, original_name: str, args: dict[str, Any]) -> ToolResult:
        """Call one tool with per-server serialization + request timeout.

        Cancellation (abort) propagates untouched; only a genuine outer
        timeout becomes a :class:`ToolError`. The SDK ``read_timeout``
        stays aligned with the outer budget.
        """
        if self._session is None or self._closed:
            raise ToolError(f"MCP server {self.desc} is not connected", tool=self.desc)
        if original_name in self.tool_policy.get("internal_tools", []):
            raise ToolError(
                "Internal lifecycle tools cannot be invoked by agents", tool=self.desc
            )
        lock = self._lock or anyio.Lock()
        async with lock:
            if self._closed or self._session is None or not self.healthy:
                raise ToolError("MCP connection is closed", tool=self.desc)
            timeout = float(self.request_timeout_seconds or 60.0)
            requested_timeout = (args or {}).get("timeout_ms")
            if (
                self.tool_policy.get("desktop_kind") == "computeruse"
                and isinstance(requested_timeout, int)
                and 0 < requested_timeout <= 2_147_483_647
            ):
                timeout = max(timeout, requested_timeout / 1000 + 15)
            owns_input = False
            try:
                try:
                    with anyio.fail_after(timeout):
                        async with self._desktop_operation(original_name):
                            if self.agent_desktop is None:
                                owns_input = await self._prepare_desktop(original_name)
                            result = await self._session.call_tool(
                                original_name,
                                dict(args or {}),
                                read_timeout_seconds=timedelta(seconds=timeout),
                                **(
                                    {"meta": self._request_meta()}
                                    if self._request_meta()
                                    else {}
                                ),
                            )
                except TimeoutError as exc:
                    await cleanup_rpc(self.notify_turn_ended("Interrupt"))
                    raise ToolError(
                        f"MCP tool '{original_name}' timed out after {timeout}s",
                        tool=original_name,
                    ) from exc
            except ToolError:
                raise
            except DesktopBusyError as exc:
                raise ToolError(str(exc), tool=original_name) from exc
            except (asyncio.CancelledError, anyio.get_cancelled_exc_class()):
                await cleanup_rpc(self.notify_turn_ended("Interrupt"))
                raise
            except Exception as exc:
                from apps.credentials.exceptions import McpOAuthUnauthorizedError

                if isinstance(exc, McpOAuthUnauthorizedError):
                    raise ToolError(
                        "MCP OAuth authorization was rejected; reconnect required",
                        tool=original_name,
                    ) from None
                raise ToolError(
                    f"MCP tool '{original_name}' failed", tool=original_name
                ) from exc
            finally:
                if owns_input and self.desktop_lease is not None:
                    await cleanup_rpc(
                        self._accessor.desktop_action(
                            "input_release", self.desktop_lease.claim()
                        )
                    )
            try:
                return normalize_call_result(result)
            except ToolError:
                raise
            except Exception as exc:  # pragma: no cover -- defensive
                raise ToolError("MCP result invalid", tool=original_name) from exc

    async def finish(self) -> None:
        """Fence execution and finalize recording before the final chat message."""
        if self._finished:
            return
        self._finished = True
        with anyio.CancelScope(shield=True):
            await self.notify_turn_ended()
            if self._recording_path and self.desktop_lease is not None:
                try:
                    result = await cleanup_rpc(
                        self._accessor.desktop_action(
                            "record_stop",
                            {
                                "run_id": self.desktop_lease.owner_id,
                                **self.desktop_lease.owner,
                            },
                        )
                    )
                    if result and result.get("ok"):
                        self.recording_path = self._recording_path
                except Exception:
                    log.warning("mcp_recording_close_failed", server=self.desc)

    async def aclose(self) -> None:
        """Close the session + transport (idempotent, never raises)."""
        if self._closed:
            await self._close_desktop_lease()
            return
        await self.finish()
        self._closed = True
        stack, self._stack = self._stack, None
        self._session = None
        if stack is None:
            await self._close_desktop_lease()
            return
        try:
            await stack.aclose()
        except Exception:  # pragma: no cover -- best effort
            log.warning("mcp_server_close_failed", server=self.desc)
        finally:
            await self._close_desktop_lease()

    async def _close_desktop_lease(self) -> None:
        """Best-effort authoritative RPC closure without masking owner errors."""
        if self.desktop_lease is not None and self.agent_desktop is None:
            try:
                await self.desktop_lease.aclose()
            except Exception:
                log.warning("mcp_desktop_release_failed", server=self.desc)
