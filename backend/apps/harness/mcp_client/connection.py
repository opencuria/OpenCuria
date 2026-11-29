"""Per-server MCP connections: discovery, tools, and normalized calls.

One :class:`McpServerConnection` owns exactly one SDK
:class:`~mcp.client.session.ClientSession` for one plugin MCP server
within one harness run. Discovery paginates ``list_tools`` (cursor,
duplicate guard, caps); tool calls are serialized per server with an
``anyio.Lock`` while different servers run in parallel.

A server-level failure never takes down the run: the server is skipped
and a structured health warning is logged; only missing *required*
credentials fail the run before any provider call (configured in
:mod:`apps.plugins.runtime`).
"""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import anyio
import httpx
import mcp.types as types
import structlog
from mcp.client.session import ClientSession
from pydantic import BaseModel, ConfigDict

from common import stream_diagnostics

from ..access.guest import guest_of
from ..computer_use.desktop import AgentDesktop, DesktopBusyError
from ..computer_use.desktop_leases import DesktopLease, cleanup_rpc
from ..tools.base import Tool, ToolContext, ToolError, ToolResult
from .builtin import ApprovalCheck, open_builtin_server
from .naming import TOOL_NAME_RE, mcp_tool_name
from .public_http import (
    PublicEndpointError,
    build_public_http_client,
    resolve_public_origin,
)
from .stdio import workspace_stdio_client
from .workspace_http import build_workspace_http_client, parse_mcp_http_url

log = structlog.get_logger(__name__)

#: Discovery caps (fail-closed, bounded memory).
MAX_DISCOVERY_PAGES = 1000
MAX_TOOLS_PER_SERVER = 256
MAX_SCHEMA_SERIALIZED_BYTES = 256 * 1024

#: Hard cap for decoded MCP image bytes (never unbounded into the model).
# Fits both the 8 MiB stdio line cap and 8M-character persisted attachment cap.
MAX_MCP_IMAGE_BYTES = 5 * 1024 * 1024

#: Marker for MCP-backed tools (permission key + evaluator rules).
MCP_TOOL_PREFIX = "mcp_"


class McpServerHealthError(RuntimeError):
    """Raised when a server cannot be discovered/used (skipped, not fatal)."""


def _safe_diagnostics(accessor: Any) -> dict[str, Any]:
    """Best-effort secret-free stream diagnostics (never raises)."""
    get_diagnostics = getattr(accessor, "get_stream_diagnostics", None)
    if not callable(get_diagnostics):
        return {}
    try:
        result = get_diagnostics()
    except Exception:  # pragma: no cover - logs must never break
        return {}
    return dict(result) if isinstance(result, dict) else {}


def _safe_stderr_excerpt(accessor: Any) -> str:
    """Best-effort sanitized stderr excerpt (never raises, never secrets)."""
    get_excerpt = getattr(accessor, "get_stream_stderr_excerpt", None)
    if not callable(get_excerpt):
        return ""
    try:
        result = get_excerpt()
    except Exception:  # pragma: no cover - logs must never break
        return ""
    if isinstance(result, str):
        return result[: stream_diagnostics.MAX_STDERR_EXCERPT_CHARS]
    try:
        return stream_diagnostics.sanitize_stderr_excerpt(result)
    except Exception:  # pragma: no cover - defensive
        return ""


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


class _AllowExtraArgs(BaseModel):
    """Container validating raw MCP args without lossy type mapping."""

    model_config = ConfigDict(extra="allow")

    def raw_dict(self) -> dict[str, Any]:
        return dict(self.model_dump())


def validate_mcp_args(input_schema: dict[str, Any], args: dict[str, Any]) -> None:
    """Validate *args* against the original MCP input schema.

    Uses ``jsonschema`` (an explicit backend dependency) without
    translating the schema into Pydantic types, so no constraint is
    lost. Raises :class:`ToolError` on violations.
    """
    import jsonschema

    try:
        jsonschema.validate(instance=args, schema=input_schema or {"type": "object"})
    except (
        jsonschema.ValidationError,
        jsonschema.SchemaError,
    ) as exc:
        raise ToolError(f"Invalid arguments: {exc.message}", tool="") from exc


@dataclass
class DiscoveredMcpTool:
    """One discovered MCP tool with its original schema."""

    name: str  # original MCP tool name (for call_tool)
    namespaced_name: str  # provider-facing name (permission_key)
    description: str
    input_schema: dict[str, Any]
    title: str
    annotations: dict[str, Any] | None = None


class McpTool(Tool):
    """Harness tool proxying one MCP server tool.

    The provider-facing schema is the *original* MCP ``inputSchema``
    (never a lossy Pydantic translation); ``args_schema`` stays an
    ``extra='allow'`` container so registry dispatch still validates.
    """

    def __init__(
        self,
        *,
        namespaced_name: str,
        original_name: str,
        description: str,
        input_schema: dict[str, Any],
        connection: McpServerConnection,
        title_text: str,
        annotations: dict[str, Any] | None = None,
    ) -> None:
        self.name = namespaced_name
        self.description = description or f"MCP tool {original_name}"
        self.args_schema = _AllowExtraArgs
        self.permission_key = namespaced_name
        self.truncate_direction = "head"
        self.original_name = original_name
        self.input_schema = dict(input_schema or {"type": "object"})
        self.annotations = annotations
        self._connection = connection
        self._title_text = title_text
        self.omit_tools_from = tuple(
            getattr(connection, "tool_policy", {}).get("omit_tools_from", [])
        )
        self.native_mcp_server = (
            "opencuria_"
            + getattr(connection, "plugin_slug", "managed").replace("-", "_")
            + "_"
            + getattr(connection, "server_slug", "tools").replace("-", "_")
        )
        self.execution_tool = original_name in getattr(
            connection, "tool_policy", {}
        ).get("execution_tools", [])

    async def approval_reason(self, args: dict[str, Any]) -> str | None:
        """Ask the server whether this call needs the user's approval."""
        return await self._connection.approval_reason(self.original_name, args)

    def title(self, args: BaseModel) -> str:
        """Return the Plugin / Server / Tool title for permission UI."""
        if self.execution_tool:
            value = getattr(args, "title", "")
            if isinstance(value, str) and value.strip():
                return value.strip()[:80]
        return self._title_text

    def parameters_schema(self) -> dict[str, Any]:
        """Return the original MCP input schema for provider payloads."""
        return dict(self.input_schema)

    async def execute(
        self, args: BaseModel | dict[str, Any], ctx: ToolContext
    ) -> ToolResult:
        """Validate raw args and proxy the call to the MCP server."""
        if isinstance(args, BaseModel):
            raw = dict(args.model_dump())
        elif isinstance(args, dict):
            raw = dict(args)
        else:
            raise ToolError(f"Invalid arguments for tool '{self.name}'", tool=self.name)
        validate_mcp_args(self.input_schema, raw)
        try:
            return await self._connection.call_tool(self.original_name, raw)
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(
                f"MCP tool '{self.original_name}' failed", tool=self.name
            ) from exc


def build_mcp_tool_title(plugin_name: str, server_name: str, tool_name: str) -> str:
    """Return the human title ``Plugin / Server / Tool``."""
    return f"{plugin_name} / {server_name} / {tool_name}"


def check_name_collisions(
    namespaced: list[str], *, existing: list[str] | None = None
) -> None:
    """Fail closed on duplicate or core-overwriting namespaced names.

    The run-scoped :class:`McpRuntime` supplies names already claimed by
    core tools and earlier servers; a collision skips the current server
    instead of failing the whole run.
    """
    seen: set[str] = set()
    core = {name.strip().lower() for name in (existing or [])}
    for name in namespaced:
        lowered = name.strip().lower()
        if lowered in seen:
            raise McpServerHealthError(f"Duplicate MCP tool name: {name}")
        if lowered in core:
            raise McpServerHealthError(f"MCP tool name overwrites a core tool: {name}")
        seen.add(lowered)


def _check_input_schema(schema: dict[str, Any]) -> None:
    """Validate an MCP ``inputSchema`` at discovery (fail-closed).

    An invalid schema skips the whole server (see ``open``): never fall
    back to a permissive object schema, which would widen the tool.
    """
    import jsonschema

    try:
        jsonschema.validators.validator_for(schema).check_schema(schema)
    except (jsonschema.SchemaError, jsonschema.ValidationError) as exc:
        raise McpServerHealthError("MCP tool schema is invalid") from exc
    if not isinstance(schema, dict) or schema.get("type", "object") != "object":
        raise McpServerHealthError("MCP tool schema must be an object schema")


async def discover_tools(
    session: ClientSession, *, server_desc: str = ""
) -> list[types.Tool]:
    """Paginate ``list_tools`` with cursor + duplicate guards and caps."""
    collected: list[types.Tool] = []
    seen_cursors: set[str] = set()
    cursor: str | None = None
    for _ in range(MAX_DISCOVERY_PAGES):
        try:
            page = await session.list_tools(cursor=cursor)
        except Exception as exc:
            # Secret-free on purpose: the chained exception (``from
            # exc``) keeps the traceback for debugging, but the health
            # message itself only carries the exception *type* — remote
            # error text may echo request data.
            raise McpServerHealthError(
                "MCP discovery failed for "
                f"{server_desc or 'server'}: {type(exc).__name__}"
            ) from exc
        tools = list(page.tools or [])
        for tool in tools:
            try:
                serialized = json.dumps(tool.inputSchema or {}).encode("utf-8")
            except Exception:  # pragma: no cover - defensive
                serialized = b"{}"
            if len(serialized) > MAX_SCHEMA_SERIALIZED_BYTES:
                raise McpServerHealthError(
                    f"MCP tool '{tool.name}' schema exceeds "
                    f"{MAX_SCHEMA_SERIALIZED_BYTES} bytes"
                )
            collected.append(tool)
            if len(collected) > MAX_TOOLS_PER_SERVER:
                raise McpServerHealthError(
                    f"MCP server {server_desc or ''} exposes more than "
                    f"{MAX_TOOLS_PER_SERVER} tools"
                )
        cursor = getattr(page, "nextCursor", None)
        if not cursor:
            return collected
        if cursor in seen_cursors:
            raise McpServerHealthError(
                f"MCP discovery cursor repeated for {server_desc or 'server'}"
            )
        seen_cursors.add(cursor)
    raise McpServerHealthError(
        f"MCP discovery exceeded {MAX_DISCOVERY_PAGES} pages "
        f"for {server_desc or 'server'}"
    )


def normalize_call_result(result: types.CallToolResult) -> ToolResult:
    """Normalize an MCP ``CallToolResult`` into a harness ``ToolResult``.

    - ``isError`` -> :class:`ToolError` (existing tool-error path).
    - ``TextContent`` blocks are joined; ``structuredContent`` is appended
      as JSON when no text exists (or supplements it).
    - ``ResourceLink``/``EmbeddedResource`` become readable descriptors.
    - Bounded image blocks become tool attachments for the model and
      persisted chat.
    """
    if getattr(result, "isError", False):
        texts = [
            block.text
            for block in (result.content or [])
            if getattr(block, "type", "") == "text"
        ]
        message = "\n".join(texts).strip() or "MCP tool reported an error"
        private_meta = getattr(result, "meta", None) or {}
        content = (
            [{"type": "text", "text": message[:4000]}]
            if "codex/nodeReplExecutionDurationMs" in private_meta
            else None
        )
        raise ToolError(message[:2000], tool="", content=content)
    texts: list[str] = []
    attachments: list[dict[str, str]] = []
    content: list[dict[str, Any]] = []
    for block in result.content or []:
        block_type = getattr(block, "type", "")
        if block_type == "text":
            texts.append(getattr(block, "text", "") or "")
            content.append({"type": "text", "text": block.text})
        elif block_type == "image":
            mime = str(getattr(block, "mimeType", "") or "").lower()
            data = str(getattr(block, "data", "") or "")
            descriptor, attachment = _decode_image_block(mime, data, len(attachments))
            if attachment:
                attachments.append(attachment)
                content.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": attachment["url"]},
                    }
                )
            if descriptor:
                texts.append(descriptor)
        elif block_type == "resource_link":
            uri = str(getattr(block, "uri", "") or "")
            name = str(getattr(block, "name", "") or uri)
            texts.append(f"[resource: {name} ({uri})]")
        elif block_type == "resource":
            resource = getattr(block, "resource", None)
            texts.append(_embedded_resource_text(resource))
        elif block_type == "audio":
            mime = str(getattr(block, "mimeType", "") or "audio")
            texts.append(f"[audio content ({mime}) not supported]")
        else:  # pragma: no cover - forward-compatible
            texts.append(f"[unsupported MCP content: {block_type}]")
    structured = getattr(result, "structuredContent", None)
    if structured:
        try:
            rendered = json.dumps(structured, ensure_ascii=False, sort_keys=True)
        except Exception:  # pragma: no cover - defensive
            rendered = str(structured)
        if not texts:
            texts.append(rendered)
        elif (
            rendered
            and rendered not in "\n".join(texts)
            and not _serializes(texts, structured)
        ):
            texts.append(rendered)
    output = "\n".join(part for part in texts if part).strip()
    private_meta = getattr(result, "meta", None) or {}
    is_computer_use = "codex/nodeReplExecutionDurationMs" in private_meta
    if not output and not is_computer_use:
        output = "[MCP tool returned no text output]"
    metadata = {"attachments": attachments} if attachments else {}
    computer_use = (
        structured.get("computer_use") if isinstance(structured, dict) else None
    )
    if isinstance(computer_use, dict):
        metadata["computer_use"] = {
            key: value[:240]
            for key, value in computer_use.items()
            if key in {"title", "code", "effect_status"} and isinstance(value, str)
        }
    return ToolResult(
        output=output,
        metadata=metadata,
        attachments=attachments,
        content=content if is_computer_use else None,
    )


def _serializes(texts: list[str], structured: Any) -> bool:
    """Whether a text block already is *structured* as JSON (MCP spec advice)."""
    for text in texts:
        try:
            if json.loads(text) == structured:
                return True
        except ValueError:
            continue
    return False


def _decode_image_block(
    mime: str, data: str, attachment_count: int
) -> tuple[str, dict[str, str] | None]:
    """Decode a bounded image into a model-visible attachment.

    Keep at most two images (the persistence cap). Restrict MIME to
    formats accepted by our image provider path;
    never send untrusted/unsupported MIME data URLs to a provider.
    """
    import base64 as _base64

    supported = {"image/png", "image/jpeg", "image/gif", "image/webp"}
    normalized_mime = "image/jpeg" if mime == "image/jpg" else mime
    if normalized_mime not in supported:
        return f"[image ({mime or 'unknown'}) not supported]", None
    if not data:
        return "[empty image content]", None
    if len(data) > (MAX_MCP_IMAGE_BYTES * 4) // 3 + 16:
        return f"[image ({mime}) exceeds {MAX_MCP_IMAGE_BYTES} byte limit]", None
    if attachment_count >= 2:
        return f"[additional image ({mime}) omitted]", None
    try:
        raw = _base64.b64decode(data, validate=True)
    except Exception:
        return f"[image ({mime}) with undecodable data]", None
    if len(raw) > MAX_MCP_IMAGE_BYTES:
        return (
            (
                f"[image ({mime}, {len(raw)} bytes) exceeds "
                f"{MAX_MCP_IMAGE_BYTES} byte limit]"
            ),
            None,
        )
    attachment = {
        "type": "file",
        "mime": normalized_mime,
        "url": f"data:{normalized_mime};base64,{data}",
        "filename": "",
    }
    return "", attachment


def _embedded_resource_text(resource: Any) -> str:
    """Render an embedded resource as a short text descriptor."""
    if resource is None:
        return "[embedded resource]"
    uri = str(getattr(resource, "uri", "") or "")
    mime = str(getattr(resource, "mimeType", "") or "")
    text = getattr(resource, "text", None)
    if isinstance(text, str) and text.strip():
        snippet = text.strip()
        if len(snippet) > 4000:
            snippet = snippet[:4000] + "…"
        prefix = (
            f"[embedded resource {uri} ({mime})]"
            if uri or mime
            else "[embedded resource]"
        )
        return f"{prefix}\n{snippet}"
    blob = getattr(resource, "blob", None)
    size_note = ""
    if isinstance(blob, str) and blob:
        # Never str() the whole payload: it is already a base64 string
        # in memory — its length alone sizes the descriptor.
        size_note = f" ({len(blob)} chars)"
    label = uri or mime or "resource"
    return f"[embedded resource: {label}{size_note}]"


@dataclass
class McpServerConnection:
    """One live MCP server connection for one harness run.

    A chat's Computer Use connection is kept across runs by
    :mod:`apps.harness.computer_use.session_host`; :meth:`begin_run` rebinds it.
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
                diagnostics=_safe_diagnostics(accessor),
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
                diagnostics=_safe_diagnostics(accessor),
                stderr_excerpt=_safe_stderr_excerpt(accessor),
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

    async def _open_transport(self, stack: AsyncExitStack, accessor: Any) -> None:
        """Open the workspace-local transport into ``(read, write)``."""
        transport = (self.transport or "").strip().lower()
        if transport == "stdio":
            if not self.command:
                raise McpServerHealthError(
                    f"MCP server {self.desc} has no stdio command"
                )
            ctx = workspace_stdio_client(
                accessor,
                list(self.command),
                cwd=self.cwd,
                env=dict(self.env),
                server_desc=self.desc,
                timeout=float(self.startup_timeout_seconds or 30.0),
                **(
                    {"owner": self.desktop_lease.owner}
                    if self.desktop_lease is not None
                    else {}
                ),
            )
            read, write = await stack.enter_async_context(ctx)
            self._read, self._write = read, write
        elif transport in ("streamable_http", "sse"):
            await self._open_http_transport(stack, accessor, transport)
        elif transport == "builtin":
            # OpenCuria's own management server, served in this process for
            # the workspace owner: no network hop, no credentials.
            server = await stack.enter_async_context(
                open_builtin_server(
                    self.workspace_id,
                    self.organization_id,
                    session_id=str(self.run_context.get("session_id") or ""),
                    mode=str(self.run_context.get("mode") or ""),
                )
            )
            self._read, self._write = server.streams
            self._approval_check = server.approval_reason
        else:
            raise McpServerHealthError(
                f"MCP server {self.desc} has unsupported transport '{self.transport}'"
            )

    async def _http_client_factory(
        self, accessor: Any
    ) -> Callable[[dict[str, str], httpx.Timeout], httpx.AsyncClient]:
        """Return the client builder for where this server's requests leave.

        A server bound to an OAuth credential is reached from the backend over
        pinned public HTTPS, and its bearer token never enters the workspace.
        Every other HTTP server is reached from inside the workspace, which
        may host it on its own localhost or network.
        """
        if self.oauth_credential_id is None:

            def workspace_client(
                headers: dict[str, str], timeout: httpx.Timeout
            ) -> httpx.AsyncClient:
                client, _ = build_workspace_http_client(
                    accessor,
                    self.url,
                    headers=headers,
                    timeout=timeout,
                    follow_redirects=False,
                )
                return client

            return workspace_client
        try:
            origin = await resolve_public_origin(self.url)
        except PublicEndpointError as exc:
            raise McpServerHealthError(
                f"MCP server {self.desc} is not a public HTTPS endpoint: {exc}"
            ) from None

        from apps.credentials.mcp_oauth import McpOAuthHTTPAuth

        def oauth_client(
            headers: dict[str, str], timeout: httpx.Timeout
        ) -> httpx.AsyncClient:
            if any(key.lower() == "authorization" for key in headers):
                raise McpServerHealthError(
                    "OAuth Authorization header cannot be overridden"
                )
            client = build_public_http_client(origin, headers=headers, timeout=timeout)
            client.auth = McpOAuthHTTPAuth(
                self.oauth_credential_id, self.oauth_service_id, self.url
            )
            return client

        return oauth_client

    async def _open_http_transport(
        self, stack: AsyncExitStack, accessor: Any, transport: str
    ) -> None:
        """Open an MCP HTTP client (see :meth:`_http_client_factory`).

        Each transport owns its client lifecycle: ``streamable_http``
        uses one entered client passed explicitly; ``sse`` builds its
        own per-call clients through a factory that opens a fresh
        client per SDK call (never a shared, already entered client),
        so closing stays idempotent per transport. OAuth clients always
        carry their own auth; the SDK cannot replace it.
        """
        _, _, _, _ = parse_mcp_http_url(self.url)
        timeout = httpx.Timeout(30.0, read=float(self.request_timeout_seconds or 60.0))
        new_client = await self._http_client_factory(accessor)
        if transport == "streamable_http":
            from mcp.client.streamable_http import streamable_http_client

            client = new_client(dict(self.headers or {}), timeout)
            await stack.enter_async_context(client)
            ctx = streamable_http_client(self.url, http_client=client)
            read, write, _session_id_cb = await stack.enter_async_context(ctx)
        else:
            from mcp.client.sse import sse_client

            def _factory(
                headers: dict[str, str] | None = None,
                timeout: httpx.Timeout | None = None,
                auth: Any | None = None,
            ) -> httpx.AsyncClient:
                # Fresh client per SDK call: the SDK enters/closes it itself
                # (async-with in sse_client), so no shared entered client is
                # reused here. ``auth`` is the None passed to sse_client below.
                del auth
                merged = dict(self.headers or {})
                if headers:
                    merged.update(headers)
                return new_client(merged, timeout or httpx.Timeout(30.0, read=300.0))

            ctx = sse_client(
                self.url,
                headers=dict(self.headers or {}),
                httpx_client_factory=_factory,  # type: ignore[arg-type]
            )
            read, write = await stack.enter_async_context(ctx)
        self._read, self._write = read, write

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
            from apps.credentials.mcp_oauth import McpOAuthUnauthorizedError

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
        discovered: list[DiscoveredMcpTool] = []
        for tool in raw_tools:
            try:
                schema = dict(tool.inputSchema or {"type": "object"})
            except Exception as exc:
                raise McpServerHealthError(
                    f"MCP tool '{tool.name}' has an invalid schema"
                ) from exc
            try:
                _check_input_schema(schema)
            except McpServerHealthError:
                raise
            namespaced = mcp_tool_name(self.plugin_slug, self.server_slug, tool.name)
            if not TOOL_NAME_RE.match(namespaced):
                raise McpServerHealthError(
                    f"MCP tool name out of range after namespacing: {namespaced}"
                )
            discovered.append(
                DiscoveredMcpTool(
                    name=tool.name,
                    namespaced_name=namespaced,
                    description=tool.description or "",
                    input_schema=schema,
                    title=build_mcp_tool_title(
                        self.plugin_name, self.server_name, tool.name
                    ),
                    annotations=(
                        tool.annotations.model_dump(exclude_none=True)
                        if tool.annotations is not None
                        else None
                    ),
                )
            )
        self.tools = discovered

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
            from ..computer_use.recordings import is_valid_recording_path

            path = result.get("path", "")
            if not is_valid_recording_path(path):
                raise ToolError(
                    "Invalid recording path returned by runner", tool=self.desc
                )
            self._recording_path = path
        if self.tool_policy.get("exclusive_input"):
            binding = await self._accessor.desktop_action(
                "input_acquire", lease._args()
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
                from apps.credentials.mcp_oauth import McpOAuthUnauthorizedError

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
                            "input_release", self.desktop_lease._args()
                        )
                    )
            try:
                return normalize_call_result(result)
            except ToolError:
                raise
            except Exception as exc:  # pragma: no cover - defensive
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
        if stack is not None:
            try:
                await stack.aclose()
            except Exception:  # pragma: no cover - best effort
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
