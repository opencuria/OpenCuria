"""Tool ABC, context and registry.

Every harness tool reaches the workspace exclusively through a
:class:`~apps.harness.access.base.WorkspaceAccessor` (provided via
:class:`ToolContext`). Tools never touch the local filesystem, never spawn
local shells, and never use the ORM directly.
"""

from __future__ import annotations

import abc
import base64
import binascii
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Generic, cast

import structlog
from pydantic import BaseModel
from typing_extensions import TypeVar

from apps.harness.access.base import (
    WorkspaceAccessor,
    sanitize_exec_workdir,
    validate_harness_env,
)
from apps.harness.access.guest import guest_of
from apps.harness.constants import DEFAULT_MAX_DEPTH
from apps.harness.permissions.approvals import Approval
from apps.harness.providers.base import ToolSchema
from apps.harness.redaction import secret_variants, strip_secrets, strip_secrets_deep

from .spill import preserve_full_output
from .truncate import truncate_tool_output

log = structlog.get_logger(__name__)

#: A tool's argument model (tools without one take any validated model).
ArgsT = TypeVar("ArgsT", bound=BaseModel, default=BaseModel)
#: Returns the secret values a run's tool results must never show.
SecretSource = Callable[[], Awaitable[Iterable[str]]]


class ToolError(Exception):
    """Raised when a tool cannot fulfill a validly dispatched call."""

    def __init__(
        self,
        message: str,
        *,
        tool: str = "",
        content: list[dict[str, Any]] | None = None,
    ) -> None:
        self.tool = tool
        self.content = content
        super().__init__(message)


@dataclass
class SubtaskLink:
    """The child run a ``task`` call waits for; empty until it started.

    It belongs to the call: another worker that continues the call waits for
    the same child instead of starting a second one.
    """

    subtask_id: str = ""
    child_session_id: str = ""
    #: The child's answer.
    message_id: str = ""
    agent: str = ""
    #: The call continued an earlier child.
    resumed: bool = False


@dataclass
class ToolContext:
    """Runtime context handed to every tool execution.

    ``depth``/``max_depth`` implement the subagent recursion limit
    (OpenCode-style): the top-level turn runs at ``depth=0``; each
    ``task`` child runs at ``depth+1``. When ``depth >= max_depth`` the
    runner withholds the ``task`` tool (and denies direct calls), so
    nesting cannot recurse without a bound. ``todowrite`` is additionally
    withheld from any child (``depth > 0``).

    ``model`` carries the parent's effective model for inheritance.
    ``run_subagent`` delegates child execution to the persistent harness
    service; ``registry`` supplies the active todo service for events.

    ``repeated`` marks a call that already began in the worker its run came
    from; ``subtask`` keeps the child it started there (None: the call never
    leaves its worker).
    """

    session_id: str
    workspace_id: str
    accessor: WorkspaceAccessor
    agent_name: str = ""
    directory: str = "/workspace"
    depth: int = 0
    max_depth: int = DEFAULT_MAX_DEPTH
    model: str = ""
    registry: ToolRegistry | None = None
    run_subagent: Any | None = None
    call_id: str = ""
    on_question: Callable[..., Awaitable[list[Any]]] | None = None
    question_timeout: float | None = None
    agent_scope: str = ""
    repeated: bool = False
    subtask: SubtaskLink | None = None


@dataclass
class ToolResult:
    """Structured result returned by every tool.

    ``attachments`` carries generic file attachments (OpenCode parity):
    each entry is ``{"type": "file", "mime": str,
    "url": "data:<mime>;base64,<payload>", "filename": str}``.
    ``filename`` is the workspace basename (``""`` fallback) so
    providers and compaction can name the file without parsing the
    data URL. Tools that produce attachments should also mirror them
    into ``metadata["attachments"]`` for ``HarnessPart`` persistence.
    ``ToolRegistry.execute`` only clips ``output`` and never truncates
    ``attachments``.
    """

    output: str
    truncated: bool = False
    metadata: dict[str, Any] = field(default_factory=dict[str, Any])
    attachments: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    # Checked provider content preserves MCP block boundaries and ordering.
    content: list[dict[str, Any]] | None = None


def command_target(
    tool: str, workdir: str, env: dict[str, str] | None, ctx: ToolContext
) -> tuple[str, dict[str, str]]:
    """Return a command's checked working directory and environment.

    An empty *workdir* runs in the context's directory.

    Raises:
        ToolError: The directory is invalid or the environment sets a
            blocked variable.
    """
    try:
        safe_workdir = sanitize_exec_workdir(
            workdir or ctx.directory, guest_of(ctx.accessor)
        )
        safe_env = validate_harness_env(env or {})
    except ValueError as exc:
        raise ToolError(str(exc), tool=tool) from exc
    return safe_workdir, safe_env


class Tool(abc.ABC, Generic[ArgsT]):
    """Abstract base class for all harness tools, typed by their arguments."""

    omit_tools_from: tuple[str, ...] = ()

    name: str = ""
    description: str = ""
    args_schema: type[ArgsT]
    permission_key: str = ""
    truncate_direction: str = "head"

    def title(self, _args: ArgsT, /) -> str:
        """Return a short human-readable title for this invocation.

        The default names the tool; tools describe their arguments.
        """
        return self.name or type(self).__name__

    def parameters_schema(self) -> dict[str, Any]:
        """Return the JSON schema advertised to the provider.

        Default: the Pydantic v2 ``args_schema``. MCP tools override
        this with the original MCP ``inputSchema`` (validated at
        discovery, never a lossy translation).
        """
        return self.args_schema.model_json_schema()

    async def approval(self, args: dict[str, Any]) -> Approval | None:
        """Return what the user must approve before this call, or None.

        It turns an allowed call into an ``ask`` in every engine; denials
        still win. Default: no extra approval.
        """

    def coerce_args(self, args: BaseModel | dict[str, Any]) -> ArgsT:
        """Validate *args* against the tool schema.

        Accepts an already-validated model (pass-through) or a raw dict
        (validated via pydantic). Direct ``tool.execute({...})`` calls in
        tests and future callers therefore behave like registry dispatch.
        """
        if isinstance(args, self.args_schema):
            return args
        if isinstance(args, dict):
            return self.args_schema.model_validate(args)
        raise ToolError(
            f"Invalid arguments for tool '{self.name}': {type(args).__name__}",
            tool=self.name,
        )

    @abc.abstractmethod
    async def execute(
        self, args: BaseModel | dict[str, Any], ctx: ToolContext
    ) -> ToolResult:
        """Execute the tool with validated *args* in context *ctx*."""


def _strip_attachment(attachment: dict[str, Any], secrets: tuple[str, ...]) -> None:
    """Strip secrets from a text data-URL attachment; images stay as they are."""
    url = attachment.get("url")
    if not isinstance(url, str) or not url.startswith("data:text/"):
        return
    header, _, payload = url.partition(",")
    if not header.endswith(";base64"):
        attachment["url"] = f"{header},{strip_secrets(payload, secrets)}"
        return
    try:
        text = base64.b64decode(payload, validate=True).decode()
    except (binascii.Error, UnicodeDecodeError):
        return
    stripped = strip_secrets(text, secrets)
    if stripped != text:
        attachment["url"] = f"{header},{base64.b64encode(stripped.encode()).decode()}"


def strip_result_secrets(result: ToolResult, secrets: tuple[str, ...]) -> None:
    """Remove secret values from everything a result shows, in place.

    Images cannot be redacted; text, text blocks, metadata and text
    attachments can.
    """
    result.output = strip_secrets(result.output, secrets)
    result.metadata = cast(
        "dict[str, Any]", strip_secrets_deep(result.metadata, secrets)
    )
    if result.content is not None:
        result.content = [
            {**block, "text": strip_secrets(block["text"], secrets)}
            if block.get("type") == "text" and isinstance(block.get("text"), str)
            else block
            for block in result.content
        ]
    for attachment in result.attachments:
        _strip_attachment(attachment, secrets)


def _stripped_error(exc: Exception, secrets: tuple[str, ...]) -> ToolError | None:
    """Return *exc* without secret values, or None when it shows none."""
    message = str(exc)
    content = exc.content if isinstance(exc, ToolError) else None
    stripped = strip_secrets(message, secrets)
    safe_content = (
        cast("list[dict[str, Any]]", strip_secrets_deep(content, secrets))
        if content is not None
        else None
    )
    if stripped == message and safe_content == content:
        return None
    tool = exc.tool if isinstance(exc, ToolError) else ""
    return ToolError(stripped, tool=tool, content=safe_content)


class ToolRegistry:
    """Register, validate and execute harness tools.

    ``secrets``, when set, names values (e.g. website-login passwords) no
    tool result or error may show; :meth:`execute` strips them, also in
    their encoded forms, before truncation and spill.
    """

    def __init__(self) -> None:
        self._tools: dict[str, Tool[Any]] = {}
        self.secrets: SecretSource | None = None

    async def _secrets(self) -> tuple[str, ...]:
        """Return the current secret values with their encoded forms."""
        if self.secrets is None:
            return ()
        return secret_variants(await self.secrets())

    def register(self, tool: Tool[Any]) -> Tool[Any]:
        """Register *tool* under its ``name``."""
        if not tool.name or not tool.name.strip():
            raise ValueError("Tool must define a non-empty name")
        key = tool.name.strip().lower()
        if key in self._tools:
            raise ValueError(f"Tool already registered: {tool.name}")
        self._tools[key] = tool
        log.debug("tool_registered", tool=tool.name)
        return tool

    def unregister(self, name: str) -> Tool[Any] | None:
        """Remove and return the tool registered as *name*, if any."""
        tool = self._tools.pop(name.strip().lower(), None)
        if tool is not None:
            log.debug("tool_unregistered", tool=tool.name)
        return tool

    def get(self, name: str) -> Tool[Any]:
        """Return the tool registered as *name*."""
        try:
            return self._tools[name.strip().lower()]
        except KeyError as exc:
            raise KeyError(f"Unknown tool: {name}") from exc

    def list(self) -> list[Tool[Any]]:
        """Return all registered tools in registration order."""
        return list(self._tools.values())

    def names(self) -> list[str]:
        """Return all registered tool names."""
        return [tool.name for tool in self._tools.values()]

    def __contains__(self, name: object) -> bool:
        """Return True when a tool called *name* is registered."""
        return isinstance(name, str) and name.strip().lower() in self._tools

    def schemas(self) -> list[ToolSchema]:
        """Return LLM function-calling schemas for all tools.

        The JSON schema comes from each tool's ``parameters_schema()``
        (MCP tools serve the original MCP ``inputSchema``), so provider
        payloads stay in sync with validation.
        """
        return [
            ToolSchema(
                name=tool.name,
                description=tool.description,
                parameters=tool.parameters_schema(),
            )
            for tool in self._tools.values()
        ]

    async def execute(
        self,
        name: str,
        args: BaseModel | dict[str, Any],
        ctx: ToolContext,
    ) -> ToolResult:
        """Validate *args*, execute the named tool and bound its output."""
        tool = self.get(name)
        validated = tool.coerce_args(args)
        log.info(
            "tool_execute",
            tool=tool.name,
            session_id=ctx.session_id,
            agent=ctx.agent_name,
        )
        try:
            result = await tool.execute(validated, ctx)
        except Exception as exc:
            stripped = _stripped_error(exc, await self._secrets())
            if stripped is None:
                raise
            raise stripped from None
        secrets = await self._secrets()
        if secrets:
            strip_result_secrets(result, secrets)
        direction = getattr(tool, "truncate_direction", "head")
        if direction not in ("head", "tail"):
            direction = "head"
        clipped = truncate_tool_output(
            result.output,
            direction=direction,
        )
        if clipped.truncated:
            full_output = result.output
            result.output = clipped.content
            await preserve_full_output(ctx, result, full_output)
        return result
