"""Per-server MCP connections: discovery, tools, and normalized calls.

One :class:`McpServerConnection` owns exactly one SDK
:class:`~mcp.client.session.ClientSession` for one plugin MCP server
within one harness run. Discovery paginates ``list_tools`` (cursor,
duplicate guard, caps); tool calls are serialized per server with an
``anyio.Lock`` while different servers run in parallel.

A server-level failure never takes down the run: the server is skipped and a
structured health warning is logged; only missing *required* credentials fail
the run before any provider call (:mod:`apps.plugins.services.runtime`).
"""

from __future__ import annotations

import asyncio
import math
import uuid
from collections.abc import AsyncGenerator, Mapping
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import anyio
import mcp.types as types
import structlog
from mcp.client.session import ClientSession
from mcp.shared.exceptions import McpError
from typing_extensions import TypeIs

from apps.credentials.exceptions import McpOAuthUnauthorizedError
from apps.harness.access.base import ACCESSOR_FAILURES, WorkspaceAccessor
from apps.harness.access.guest import guest_of
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.access.shielding import cleanup_rpc
from apps.harness.browser.shared import SharedBrowserError, ensure_shared_browser
from apps.harness.computer_use.desktop import AgentDesktop, DesktopBusyError, InputTurn
from apps.harness.computer_use.desktop_leases import DesktopLease
from apps.harness.computer_use.recordings import is_valid_recording_path
from apps.harness.permissions.approvals import Approval
from apps.harness.tools.base import ToolError, ToolResult
from apps.harness.tools.desktop import observed_through

from .builtin import ApprovalCheck
from .discovery import (
    DiscoveredMcpTool,
    McpServerHealthError,
    McpTool,
    ToolPolicy,
    describe_tools,
    discover_tools,
)
from .results import normalize_call_result
from .stdio import accessor_diagnostics, accessor_stderr_excerpt
from .streams import SessionStreams
from .transports import (
    BuiltinScope,
    HttpEndpoint,
    OAuthBinding,
    TransportTarget,
    open_transport,
)

log = structlog.get_logger(__name__)

#: What a lifecycle call or ping over a live session raises when the server
#: or its transport fails (the connection then counts as unhealthy).
_SESSION_FAILURES: tuple[type[Exception], ...] = (
    *ACCESSOR_FAILURES,
    McpError,
    ToolError,
    anyio.ClosedResourceError,
    anyio.BrokenResourceError,
    anyio.EndOfStream,
)

#: Runner binding fields a managed server receives with every request.
_CONTEXT_BINDING_KEYS = (
    "display",
    "xauthority",
    "epoch",
    "generation",
    "input_generation",
    "dbus_session_bus_address",
)


def _is_group(exc: BaseException) -> TypeIs[BaseExceptionGroup[BaseException]]:
    return isinstance(exc, BaseExceptionGroup)


def _first_leaf(exc: BaseException) -> BaseException:
    """Return the first actionable leaf of a (nested) exception group."""
    while _is_group(exc) and exc.exceptions:
        nested = exc.exceptions
        leaves = [
            item for item in nested if not isinstance(item, asyncio.CancelledError)
        ]
        exc = (leaves or list(nested))[0]
    return exc


def _owner_cancelled() -> bool:
    """Return True while the current task has a pending external cancellation."""
    task = asyncio.current_task()
    return task is not None and bool(task.cancelling())


@dataclass
class _ToolCall:
    """One serialized tool call and whether it claimed desktop input."""

    name: str
    arguments: dict[str, Any]
    timeout: float
    owns_input: bool = False
    #: What users did to the desktop around this call (shared desktop only).
    turn: InputTurn | None = None


@dataclass
class McpServerConnection:
    """One live MCP server connection for one harness run.

    A chat's Computer Use connection is kept across runs by
    :mod:`apps.harness.mcp_client.session_host`; :meth:`begin_run` rebinds it.
    ``env``/``headers`` hold *rendered* plaintext secrets for this run:
    they are ``repr=False`` so connection reprs in logs, tracebacks, or
    health payloads never carry credential material.
    """

    plugin_id: uuid.UUID
    plugin_slug: str
    plugin_name: str
    server_id: uuid.UUID
    server_slug: str
    server_name: str
    transport: str
    command: list[str]
    cwd: str
    url: str = ""
    env: dict[str, str] = field(default_factory=dict[str, str], repr=False)
    headers: dict[str, str] = field(default_factory=dict[str, str], repr=False)
    oauth_credential_id: uuid.UUID | None = field(default=None, repr=False)
    oauth_service_id: uuid.UUID | None = field(default=None, repr=False)
    #: Run scope; the ``builtin`` transport binds its server to it.
    workspace_id: uuid.UUID | None = None
    organization_id: uuid.UUID | None = None
    startup_timeout_seconds: float = 30.0
    request_timeout_seconds: float = 60.0
    tool_policy: Mapping[str, object] = field(default_factory=dict[str, object])
    run_context: dict[str, object] = field(
        default_factory=dict[str, object], repr=False
    )
    tools: list[DiscoveredMcpTool] = field(default_factory=list[DiscoveredMcpTool])
    healthy: bool = True
    harness_tools: list[McpTool] = field(default_factory=list[McpTool])

    desktop_lease: DesktopLease | None = field(default=None, repr=False)
    agent_desktop: AgentDesktop | None = field(default=None, repr=False)
    desktop_activation: str = "server_start"
    recording_path: str = ""

    _stack: AsyncExitStack | None = field(default=None, init=False, repr=False)
    _session: ClientSession | None = field(default=None, init=False, repr=False)
    _streams: SessionStreams | None = field(default=None, init=False, repr=False)
    #: The built-in server's approval policy (other servers have none).
    _approval_check: ApprovalCheck | None = field(default=None, init=False, repr=False)
    _lock: anyio.Lock = field(default_factory=anyio.Lock, init=False, repr=False)
    _closed: bool = field(default=False, init=False)
    _accessor: WorkspaceAccessor | None = field(default=None, init=False, repr=False)
    _turn_ended: bool = field(default=False, init=False)
    #: The run's terminal "Stop" was sent; it fences the turn even after an
    #: earlier interrupt notification.
    _turn_stopped: bool = field(default=False, init=False)
    _recording_path: str = field(default="", init=False)
    _finished: bool = field(default=False, init=False)

    @property
    def desc(self) -> str:
        """Return ``plugin/server`` for logs and errors."""
        return f"{self.plugin_slug}/{self.server_slug}"

    @property
    def policy(self) -> ToolPolicy:
        """Return the typed view of :attr:`tool_policy`."""
        return ToolPolicy.of(self.tool_policy)

    def transport_target(self) -> TransportTarget:
        """Return where and how this server's transport opens."""
        oauth = (
            OAuthBinding(self.oauth_credential_id, self.oauth_service_id)
            if self.oauth_credential_id is not None
            else None
        )
        builtin = (
            BuiltinScope(
                self.workspace_id,
                self.organization_id,
                session_id=str(self.run_context.get("session_id") or ""),
                mode=str(self.run_context.get("mode") or ""),
                user_id=str(self.run_context.get("user_id") or ""),
            )
            if self.workspace_id is not None and self.organization_id is not None
            else None
        )
        return TransportTarget(
            desc=self.desc,
            kind=(self.transport or "").strip().lower(),
            stdio=ProcessStreamLaunch(
                list(self.command),
                self.cwd,
                dict(self.env),
                timeout=float(self.startup_timeout_seconds or 30.0),
                owner=(
                    self.desktop_lease.owner if self.desktop_lease is not None else None
                ),
            ),
            http=HttpEndpoint(
                self.url,
                dict(self.headers or {}),
                oauth,
                request_timeout=float(self.request_timeout_seconds or 60.0),
            ),
            builtin=builtin,
        )

    async def approval(self, tool: str, arguments: dict[str, Any]) -> Approval | None:
        """Return what the user must approve before *tool* gets *arguments*.

        Only the built-in server declares approvals; a failing check fails
        closed and asks.
        """
        if self._approval_check is None:
            return None
        try:
            return await self._approval_check(tool, dict(arguments))
        except Exception:
            # Fail-closed boundary: any failure of the policy asks the user.
            log.warning(
                "mcp_approval_check_failed",
                server=self.desc,
                tool=tool,
                exc_info=True,
                secret_safe=True,
            )
            # Nobody knows what is approved here, so no answer covers another call.
            return Approval("OpenCuria could not check this call", str(uuid.uuid4()))

    async def open(self, accessor: WorkspaceAccessor) -> list[DiscoveredMcpTool]:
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
        self._accessor = accessor
        stack = AsyncExitStack()
        timeout = float(self.startup_timeout_seconds or 30.0)
        log.info(
            "mcp_server_open",
            server=self.desc,
            transport=(self.transport or "").strip().lower(),
            timeout_s=timeout,
        )
        started = False
        scope = stack.enter_context(anyio.fail_after(timeout))
        try:
            started = await self._start(stack, accessor)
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
            # chained traceback (kept via ``exc_info`` in record_skip).
            log.warning(
                "mcp_server_open_failed",
                server=self.desc,
                error_type=type(exc).__name__,
                diagnostics=accessor_diagnostics(accessor),
                stderr_excerpt=accessor_stderr_excerpt(accessor),
            )
            raise
        finally:
            if not started:
                await self._release_startup_lease()
        # Startup succeeded: disarm the timeout for the connection's
        # lifetime. The scope is still exited by the stack (last, after
        # the session/transport) exactly once in ``aclose``.
        scope.deadline = math.inf
        self._stack = stack
        log.info("mcp_server_open_ok", server=self.desc, tools=len(self.tools))
        return list(self.tools)

    async def _start(self, stack: AsyncExitStack, accessor: WorkspaceAccessor) -> bool:
        """Run the startup steps; return False when the stack swallowed a failure."""
        try:
            await self._prepare_startup_desktop(accessor)
            await self._open_transport(stack, accessor)
            await self._open_session(stack)
            await self._discover()
        except BaseException as exc:
            if not await self._unwind_failed_start(stack, exc):
                raise
            return False
        return True

    async def _unwind_failed_start(
        self, stack: AsyncExitStack, exc: BaseException
    ) -> bool:
        """Pass a startup failure through the stack's scopes in LIFO order.

        ``fail_after`` must see its own cancellation to turn it into
        ``TimeoutError``; ``aclose()`` would lose that exception state.
        Return whether the stack suppressed *exc*; raise a health error when
        an SDK failure (not the run's owner) cancelled the startup.
        """
        cancelled = isinstance(exc, asyncio.CancelledError)
        try:
            suppressed = await stack.__aexit__(type(exc), exc, exc.__traceback__)
        except TimeoutError:
            # The startup deadline is converted to a health error by open().
            raise
        except Exception as close_exc:
            # SDK task groups may wrap the original health error in an
            # ExceptionGroup. Keep the actionable startup failure while
            # logging unexpected teardown failures.
            cause = _first_leaf(close_exc)
            log.warning(
                "mcp_server_open_close_failed",
                server=self.desc,
                error_type=type(close_exc).__name__,
                cause_type=type(cause).__name__,
                exc_info=close_exc,
                secret_safe=True,
            )
            if cancelled and not _owner_cancelled():
                # A failed SDK child cancelled this task through the SDK's
                # own (now exited) scope. That is a server failure, never an
                # abort of the run.
                raise McpServerHealthError(
                    f"MCP server {self.desc} startup failed ({type(cause).__name__})"
                ) from cause
            return False
        if cancelled and not _owner_cancelled():
            raise McpServerHealthError(
                f"MCP server {self.desc} startup was interrupted"
            ) from exc
        return bool(suppressed)

    async def _prepare_startup_desktop(self, accessor: WorkspaceAccessor) -> None:
        """Bind the desktop environment; hold it when the server needs it at once."""
        lease = self.desktop_lease
        if lease is None:
            return
        desktop = self.agent_desktop
        binding = desktop.binding if desktop is not None else await lease.reserve()
        self.env.update(guest_of(accessor).desktop_environment(binding))
        if self.desktop_activation != "server_start":
            return
        if desktop is not None:
            await desktop.action("start")
        else:
            await lease.hold()

    async def _release_startup_lease(self) -> None:
        """Release a per-run lease a failed startup reserved."""
        if self.desktop_lease is None or self.agent_desktop is not None:
            return
        try:
            await self.desktop_lease.aclose()
        except BaseException:
            # Compensation boundary: the startup failure stays the outcome.
            log.warning(
                "mcp_desktop_compensation_failed",
                server=self.desc,
                exc_info=True,
                secret_safe=True,
            )

    async def _open_transport(
        self, stack: AsyncExitStack, accessor: WorkspaceAccessor
    ) -> None:
        """Open the workspace-local transport into ``(read, write)``."""
        opened = await open_transport(stack, accessor, self.transport_target())
        self._streams = opened.streams
        self._approval_check = opened.approval_check

    async def _open_session(self, stack: AsyncExitStack) -> None:
        """Enter ``ClientSession`` and run ``initialize``."""
        if self._streams is None:
            raise McpServerHealthError(f"MCP server {self.desc} has no transport")
        read, write = self._streams
        session = ClientSession(
            read,
            write,
            read_timeout_seconds=timedelta(
                seconds=float(self.request_timeout_seconds or 60.0)
            ),
        )
        await stack.enter_async_context(session)
        try:
            await session.initialize()
        except McpServerHealthError:
            raise
        except McpOAuthUnauthorizedError:
            raise McpServerHealthError(
                "MCP OAuth authorization failed; reconnect required"
            ) from None
        except Exception as exc:
            raise McpServerHealthError(
                f"MCP server {self.desc} initialize failed"
            ) from exc
        self._session = session

    async def _discover(self) -> None:
        """Discover tools into :attr:`tools` (health error on invalid)."""
        if self._session is None:
            raise McpServerHealthError(f"MCP server {self.desc} has no session")
        raw_tools = await discover_tools(self._session, server_desc=self.desc)
        self.tools = describe_tools(
            raw_tools,
            plugin_slug=self.plugin_slug,
            plugin_name=self.plugin_name,
            server_slug=self.server_slug,
            server_name=self.server_name,
        )

    def model_tools(self) -> list[DiscoveredMcpTool]:
        """Filter model exposure independently from internal tool discovery."""
        policy = self.policy
        exposed = policy.exposed_tools
        internal = set(policy.internal_tools)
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
        hidden = internal | set(policy.hidden_tools)
        return [
            tool
            for tool in self.tools
            if tool.name not in hidden and (exposed is None or tool.name in exposed)
        ]

    def _request_meta(self) -> dict[str, Any] | None:
        if not self.policy.on_run_end:
            return None
        if self.agent_desktop is not None:
            binding = self.agent_desktop.binding
        elif self.desktop_lease is not None:
            binding = self.desktop_lease.binding
        else:
            binding = {}
        context = {
            **self.run_context,
            **{key: binding[key] for key in _CONTEXT_BINDING_KEYS if key in binding},
        }
        return {"opencuria/context": context}

    def begin_run(self, run_context: dict[str, object]) -> None:
        """Bind a kept connection to the next run of its chat."""
        self.run_context = dict(run_context)
        self._turn_ended = False
        self._turn_stopped = False
        self._finished = False
        self._recording_path = ""
        self.recording_path = ""

    async def check_alive(self, wait_seconds: float = 5.0) -> bool:
        """Confirm the server still answers an MCP ping, bypassing the call lock."""
        session = self._session
        if session is None or self._closed or not self.healthy:
            return False
        try:
            await asyncio.wait_for(session.send_ping(), wait_seconds)
        except _SESSION_FAILURES:
            return False
        return True

    async def notify_turn_ended(self, reason: str = "Stop") -> None:
        """Send a bounded control request without waiting on the execution lock.

        ``Stop`` ends the run's turn (fenced by the server, state kept) and is
        sent once per run; ``Interrupt`` and ``DesktopStop`` only cancel the
        active execution and are sent once per desktop operation.
        """
        name = self.policy.on_run_end
        session = self._session
        if not name or session is None or not self.healthy:
            return
        if reason == "Stop":
            if self._turn_stopped:
                return
            self._turn_stopped = True
        elif self._turn_ended:
            return
        self._turn_ended = True
        if self.desktop_lease is not None:
            # A runner that restarts takes longer than the server may.
            with suppress(*ACCESSOR_FAILURES):
                await self.desktop_lease.probe()
        try:
            result = await asyncio.wait_for(
                session.call_tool(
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
        except _SESSION_FAILURES:
            self.healthy = False
            log.warning(
                "mcp_lifecycle_unconfirmed",
                server=self.desc,
                exc_info=True,
                secret_safe=True,
            )

    async def _prepare_desktop(self, original_name: str) -> bool:
        """Activate only operational tools and acquire their input ownership."""
        lease = self.desktop_lease
        policy = self.policy
        required = policy.desktop_tools
        if lease is None or (required is not None and original_name not in required):
            return False
        lease.check_health()
        await lease.hold()
        if (
            policy.desktop_kind == "computeruse"
            and self.run_context.get("enable_recording")
            and not self._recording_path
        ):
            await self._start_recording(lease)
        if not policy.exclusive_input:
            return False
        binding = await self._workspace().desktop_action("input_acquire", lease.claim())
        if not binding.get("ok"):
            raise ToolError(
                "The user has control of the desktop; retry later"
                if binding.get("user_control")
                else "Workspace desktop is busy",
                tool=self.desc,
            )
        lease.binding.update(binding)
        return True

    async def _start_recording(self, lease: DesktopLease) -> None:
        """Start this run's recording; the runner names a checked path."""
        result = await self._workspace().desktop_action(
            "record_start", {"run_id": lease.owner_id, **lease.owner}
        )
        path = result.get("path", "")
        if not is_valid_recording_path(path):
            raise ToolError("Invalid recording path returned by runner", tool=self.desc)
        self._recording_path = path

    def _workspace(self) -> WorkspaceAccessor:
        """Return the accessor the connection was opened with."""
        if self._accessor is None:
            raise ToolError(f"MCP server {self.desc} is not connected", tool=self.desc)
        return self._accessor

    async def stop_desktop_work(self) -> None:
        """Confirm the worker stopped before allowing activation to be released."""
        await self.notify_turn_ended("DesktopStop")
        if not self.healthy:
            if self.desktop_lease is not None:
                await cleanup_rpc(self.desktop_lease.aclose())
            raise RuntimeError("Desktop worker stop could not be confirmed")

    def _operation_desktop(self, original_name: str) -> AgentDesktop | None:
        """Return the shared desktop a call of *original_name* operates, if any."""
        required = self.policy.desktop_tools
        if required is not None and original_name not in required:
            return None
        return self.agent_desktop

    @asynccontextmanager
    async def _desktop_operation(
        self, original_name: str
    ) -> AsyncGenerator[InputTurn | None, None]:
        """Share activation and serialization across this agent's MCP servers.

        Servers that drive the shared workspace browser get it started first.
        """
        policy = self.policy
        desktop = self._operation_desktop(original_name)
        if desktop is None:
            yield None
            return
        async with desktop.operation(exclusive_input=policy.exclusive_input) as turn:
            if policy.desktop_kind == "computeruse" and self.run_context.get(
                "enable_recording"
            ):
                await desktop.record()
            if policy.shared_browser and guest_of(desktop.accessor).x11_desktop:
                try:
                    await ensure_shared_browser(self._workspace(), desktop.environment)
                except SharedBrowserError as exc:
                    raise ToolError(str(exc), tool=self.desc) from exc
            self._turn_ended = False
            try:
                yield turn
            except BaseException:
                # Fence late native work before releasing the shared input owner.
                await cleanup_rpc(self.notify_turn_ended("Interrupt"))
                if not self.healthy and self.desktop_lease is not None:
                    await cleanup_rpc(self.desktop_lease.aclose())
                raise

    def _live_session(self) -> ClientSession | None:
        """Return the session while the connection is open."""
        return None if self._closed else self._session

    def _call_timeout(self, args: dict[str, Any]) -> float:
        """Return the call's budget; Computer Use extends it to its own timeout."""
        timeout = float(self.request_timeout_seconds or 60.0)
        requested = args.get("timeout_ms")
        if (
            self.policy.desktop_kind == "computeruse"
            and isinstance(requested, int)
            and 0 < requested <= 2_147_483_647
        ):
            timeout = max(timeout, requested / 1000 + 15)
        return timeout

    async def call_tool(self, original_name: str, args: dict[str, Any]) -> ToolResult:
        """Call one tool with per-server serialization + request timeout.

        Cancellation (abort) propagates untouched; only a genuine outer
        timeout becomes a :class:`ToolError`. The SDK ``read_timeout``
        stays aligned with the outer budget.
        """
        if self._live_session() is None:
            raise ToolError(f"MCP server {self.desc} is not connected", tool=self.desc)
        if original_name in self.policy.internal_tools:
            raise ToolError(
                "Internal lifecycle tools cannot be invoked by agents", tool=self.desc
            )
        async with self._lock:
            session = self._live_session()
            if session is None or not self.healthy:
                raise ToolError("MCP connection is closed", tool=self.desc)
            call = _ToolCall(original_name, dict(args), self._call_timeout(args))
            try:
                result = await self._run_call(session, call)
            finally:
                if call.owns_input and self.desktop_lease is not None:
                    await cleanup_rpc(
                        self._workspace().desktop_action(
                            "input_release", self.desktop_lease.claim()
                        )
                    )
            return observed_through(normalize_call_result(result), call.turn)

    async def _run_call(
        self, session: ClientSession, call: _ToolCall
    ) -> types.CallToolResult:
        """Run *call*, mapping every failure but an abort to a tool error."""
        try:
            return await self._call_under_deadline(session, call)
        except ToolError:
            raise
        except DesktopBusyError as exc:
            raise ToolError(str(exc), tool=call.name) from exc
        except (asyncio.CancelledError, anyio.get_cancelled_exc_class()):
            await cleanup_rpc(self.notify_turn_ended("Interrupt"))
            raise
        except McpOAuthUnauthorizedError:
            raise ToolError(
                "MCP OAuth authorization was rejected; reconnect required",
                tool=call.name,
            ) from None
        except Exception as exc:
            raise ToolError(f"MCP tool '{call.name}' failed", tool=call.name) from exc

    async def _call_under_deadline(
        self, session: ClientSession, call: _ToolCall
    ) -> types.CallToolResult:
        """Run *call* within its budget under the desktop operation.

        Waiting while a user controls the desktop does not count against it.
        """
        desktop = self._operation_desktop(call.name)
        if desktop is not None and self.policy.exclusive_input:
            await desktop.wait_while_user_controls()
        try:
            with anyio.fail_after(call.timeout):
                async with self._desktop_operation(call.name) as turn:
                    call.turn = turn
                    if self.agent_desktop is None:
                        call.owns_input = await self._prepare_desktop(call.name)
                    return await session.call_tool(
                        call.name,
                        dict(call.arguments),
                        read_timeout_seconds=timedelta(seconds=call.timeout),
                        meta=self._request_meta(),
                    )
        except TimeoutError as exc:
            await cleanup_rpc(self.notify_turn_ended("Interrupt"))
            raise ToolError(
                f"MCP tool '{call.name}' timed out after {call.timeout}s",
                tool=call.name,
            ) from exc

    async def finish(self) -> None:
        """Fence execution and finalize recording before the final chat message."""
        if self._finished:
            return
        self._finished = True
        with anyio.CancelScope(shield=True):
            lease = self.desktop_lease
            await self.notify_turn_ended()
            if not self._recording_path or lease is None:
                return
            try:
                result = await cleanup_rpc(
                    self._workspace().desktop_action(
                        "record_stop", {"run_id": lease.owner_id, **lease.owner}
                    )
                )
            except (*ACCESSOR_FAILURES, ToolError):
                log.warning(
                    "mcp_recording_close_failed",
                    server=self.desc,
                    exc_info=True,
                    secret_safe=True,
                )
                return
            if result.get("ok"):
                self.recording_path = self._recording_path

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
        except Exception:
            # Teardown boundary: SDK sessions and transports close with any
            # error (task groups wrap them); closing must go on.
            log.warning(
                "mcp_server_close_failed",
                server=self.desc,
                exc_info=True,
                secret_safe=True,
            )
        finally:
            await self._close_desktop_lease()

    async def _close_desktop_lease(self) -> None:
        """Best-effort authoritative RPC closure without masking owner errors."""
        if self.desktop_lease is None or self.agent_desktop is not None:
            return
        try:
            await self.desktop_lease.aclose()
        except ACCESSOR_FAILURES as exc:
            log.warning(
                "mcp_desktop_release_failed", server=self.desc, error=type(exc).__name__
            )
