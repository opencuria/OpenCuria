"""Real Claude CLI runs against a local SSE Messages endpoint."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, NamedTuple, TypedDict, Unpack

from aiohttp import web

from apps.harness.contracts.engine import RunOptions, RunResult
from apps.harness.contracts.handover import PauseGate
from apps.harness.contracts.message_skills import NO_MESSAGE_SKILLS, MessageSkills
from apps.harness.contracts.steering import SteeringChannel
from apps.harness.engines.claude.engine import ClaudeEngine, ClaudeSession
from apps.harness.engines.shared.observers import EngineObservers
from apps.harness.engines.shared.session import SessionBinding, read_binding
from apps.harness.json_types import JsonObject
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.providers.base import LLMMessage
from apps.harness.tools.base import ToolRegistry
from tests.apps.harness.engines.claude.claude_fixtures import LocalSseWorkspaceAccessor


def sse(event_type: str, payload: dict[str, Any]) -> bytes:
    """Encode one Anthropic SSE event for the local fixture."""
    return f"event: {event_type}\ndata: {json.dumps(payload)}\n\n".encode()


def api_message_start(message_id: str) -> bytes:
    return sse(
        "message_start",
        {
            "type": "message_start",
            "message": {
                "id": message_id,
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-4-5",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 8, "output_tokens": 0},
            },
        },
    )


def api_tool_message(name: str, tool_id: str, arguments: dict[str, Any]) -> bytes:
    return api_calls_message(f"msg-{tool_id}", [(tool_id, name, arguments)])


def api_calls_message(
    message_id: str, calls: list[tuple[str, str, dict[str, Any]]]
) -> bytes:
    """Encode an answer that makes *calls*: (id, tool, arguments) each."""
    blocks: list[bytes] = []
    for index, (tool_id, name, arguments) in enumerate(calls):
        use = {"type": "tool_use", "id": tool_id, "name": name, "input": {}}
        delta = {"type": "input_json_delta", "partial_json": json.dumps(arguments)}
        blocks += [
            sse(kind, {"type": kind, "index": index, **fields})
            for kind, fields in (
                ("content_block_start", {"content_block": use}),
                ("content_block_delta", {"delta": delta}),
                ("content_block_stop", {}),
            )
        ]
    return b"".join(
        [
            api_message_start(message_id),
            *blocks,
            sse(
                "message_delta",
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": "tool_use", "stop_sequence": None},
                    "usage": {"output_tokens": 2},
                },
            ),
            sse("message_stop", {"type": "message_stop"}),
        ]
    )


def api_final_message(message_id: str = "final") -> bytes:
    return b"".join(
        [
            api_message_start(message_id),
            sse(
                "content_block_start",
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {"type": "text", "text": ""},
                },
            ),
            sse(
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": "fixture answer"},
                },
            ),
            sse("content_block_stop", {"type": "content_block_stop", "index": 0}),
            sse(
                "message_delta",
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                    "usage": {"output_tokens": 3},
                },
            ),
            sse("message_stop", {"type": "message_stop"}),
        ]
    )


class CliFixtureOptions(TypedDict, total=False):
    """Optional settings of one real-CLI fixture run."""

    evaluator: PermissionEvaluator | None
    mode: str
    prompt: str
    session_id: str
    #: What earlier turns stored about the conversation.
    engine_state: dict[str, Any]
    #: Collects what this run stores about it, even if it fails.
    states: list[dict[str, Any]]
    #: Collects the processes of the CLI with how they were started.
    opened: list[dict[str, Any]]
    cwd: str
    fixture_files: dict[str, bytes]
    permission_response: str
    #: Awaited before a permission request is answered.
    permission_hook: Callable[[], Awaitable[None]]
    steering: SteeringChannel
    question_hook: Callable[[], Awaitable[None]]
    #: Tells the run when to leave this worker.
    pause: PauseGate
    #: State of the run this one goes on with; it has no prompt.
    resume: JsonObject | None
    effort: str
    #: Builds the model's answer to request number n (1-based).
    responder: Callable[[dict[str, Any], int], bytes]
    child_events: list[tuple[str, dict[str, Any]]]
    #: Seconds each emitted event takes to persist (production fan-out).
    emit_delay: float
    history: list[LLMMessage]
    message_skills: MessageSkills
    refresh_plugins: Callable[[], Awaitable[object]]


class CliRun(NamedTuple):
    """What one real-CLI fixture run produced (unpacks like a tuple)."""

    result: RunResult
    events: list[dict[str, Any]]
    #: Call ids of the questions the run asked.
    questions: list[str]
    #: Model requests the CLI sent to the local endpoint.
    requests: list[dict[str, Any]]
    permissions: list[dict[str, Any]]
    #: What the run stored about the conversation, in order.
    states: list[dict[str, Any]]
    accessor: LocalSseWorkspaceAccessor

    @property
    def binding(self) -> SessionBinding:
        """The session the chat goes on with after the run."""
        return read_binding(self.states[-1], "")


class FakeAnthropic:
    """A loopback Messages API: one tool call (if offered), then an answer."""

    def __init__(
        self, tool_name: str, tool_arguments: dict[str, Any], options: CliFixtureOptions
    ) -> None:
        self.tool_name = tool_name
        self.tool_arguments = tool_arguments
        self.responder = options.get("responder")
        self.requests: list[dict[str, Any]] = []
        self.sent_tool = False

    def _offers_tool(self, payload: dict[str, Any]) -> bool:
        available = {str(item.get("name") or "") for item in payload.get("tools") or []}
        fixture = self.tool_name.removeprefix("mcp__opencuria__")
        return self.tool_name in available or any(
            name == fixture or name.endswith("__" + fixture) for name in available
        )

    def _body(self, payload: dict[str, Any]) -> bytes:
        if self.responder is not None:
            return self.responder(payload, len(self.requests))
        if self.tool_name and not self.sent_tool and self._offers_tool(payload):
            self.sent_tool = True
            return api_tool_message(
                self.tool_name, f"call-{len(self.requests)}", self.tool_arguments
            )
        return api_final_message()

    async def messages(self, request: web.Request) -> web.StreamResponse:
        payload = await request.json()
        self.requests.append(payload)
        response = web.StreamResponse(
            status=200,
            headers={"content-type": "text/event-stream", "cache-control": "no-cache"},
        )
        await response.prepare(request)
        await response.write(self._body(payload))
        await response.write_eof()
        return response

    async def serve(self) -> tuple[web.AppRunner, int]:
        """Start the endpoint on a loopback port."""
        app = web.Application(client_max_size=16 * 1024 * 1024)
        app.router.add_post("/v1/messages", self.messages)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        return runner, runner.addresses[0][1]


class _CliObservers:
    """Records what the engine reports and answers its callbacks."""

    def __init__(self, options: CliFixtureOptions) -> None:
        self.options = options
        self.emitted: list[dict[str, Any]] = []
        self.questions: list[str] = []
        self.permissions: list[dict[str, Any]] = []
        self.states = options.get("states", [])

    async def on_binding(self, engine_state: dict[str, Any]) -> None:
        self.states.append(engine_state)

    async def emit(self, event: dict[str, Any]) -> None:
        self.emitted.append(event)
        if delay := self.options.get("emit_delay", 0.0):
            # Persisting and fanning out each event takes time in production.
            await asyncio.sleep(delay)

    async def on_question(self, **kwargs: object) -> list[str]:
        self.questions.append(str(kwargs.get("call_id") or ""))
        if (hook := self.options.get("question_hook")) is not None:
            await hook()
        return ["fixture answer"]

    async def on_permission(self, **kwargs: object) -> str:
        self.permissions.append(dict(kwargs))
        if (hook := self.options.get("permission_hook")) is not None:
            await hook()
        return self.options.get("permission_response", "once")

    async def on_child_event(
        self, parent_tool_use_id: str, event: dict[str, Any]
    ) -> None:
        if (child_events := self.options.get("child_events")) is not None:
            child_events.append((parent_tool_use_id, event))


async def _pinned_cli_artifact(*_args: object) -> dict[str, Any]:
    return {"ok": True, "path": "/opt/opencuria/runtimes/claude-agent/2.1.354/claude"}


def _cli_workspace(
    tmp_path: Path, port: int, options: CliFixtureOptions
) -> LocalSseWorkspaceAccessor:
    """Return the fixture workspace with its CLI environment and files."""
    (tmp_path / "workspace").mkdir(parents=True, exist_ok=True)
    accessor = LocalSseWorkspaceAccessor(
        tmp_path,
        {
            "HOME": str(tmp_path),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}",
            "MCP_TIMEOUT": "20000",
        },
    )
    accessor.opened = options.get("opened", [])
    for relative, content in options.get("fixture_files", {}).items():
        target = accessor.guest_path(f"/workspace/{relative}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        accessor.seed_file(f"/workspace/{relative}", content)
    return accessor


async def run_local_cli_fixture(
    tmp_path: Path,
    *,
    tool_name: str,
    tool_arguments: dict[str, Any],
    tools: ToolRegistry,
    **options: Unpack[CliFixtureOptions],
) -> CliRun:
    """Run the actual pinned SDK CLI against an in-process local SSE endpoint."""
    model = FakeAnthropic(tool_name, tool_arguments, options)
    server, port = await model.serve()
    accessor = _cli_workspace(tmp_path, port, options)
    observers = _CliObservers(options)
    engine = ClaudeEngine(
        tools=tools,
        accessor=accessor,
        observers=EngineObservers(
            emit=observers.emit,
            on_child_event=observers.on_child_event,
            on_binding=observers.on_binding,
        ),
        evaluator=options.get("evaluator"),
        session=ClaudeSession(
            auth_env={"ANTHROPIC_API_KEY": "sk-ant-test-fixture-only"},
            binding=read_binding(options.get("engine_state", {}), ""),
            engine_state=options.get("engine_state"),
            effort=options.get("effort", "high"),
            artifact_ensurer=_pinned_cli_artifact,
        ),
    )
    run_options = RunOptions(
        session_id=options.get("session_id") or str(uuid.uuid4()),
        workspace_id=accessor.workspace_id,
        cwd=options.get("cwd") or "/workspace",
        history=options.get("history", []),
        message_skills=options.get("message_skills", NO_MESSAGE_SKILLS),
        on_question=observers.on_question,
        on_permission=observers.on_permission,
        steering=options.get("steering"),
        refresh_plugins=options.get("refresh_plugins"),
        pause=options.get("pause") or PauseGate(),
        resume=options.get("resume"),
    )
    mode = options.get("mode", "build")
    try:
        result = await asyncio.wait_for(
            engine.run(
                options.get("prompt", DEFAULT_CLI_PROMPT),
                "plan" if mode == "plan" else "build",
                "sonnet",
                mode,
                run_options,
            ),
            timeout=60,
        )
    finally:
        await server.cleanup()
    return CliRun(
        result,
        observers.emitted,
        observers.questions,
        model.requests,
        observers.permissions,
        observers.states,
        accessor,
    )


DEFAULT_CLI_PROMPT = "Use the available test tool, then answer fixture."


def system_text(request: dict[str, Any]) -> str:
    """Flatten the system prompt as sent to Anthropic by the real CLI."""
    system = request.get("system")
    if isinstance(system, str):
        return system
    if isinstance(system, list):
        return "\n".join(
            str(block.get("text") or "") for block in system if isinstance(block, dict)
        )
    return ""


def tool_schemas(request: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the provider-facing schemas captured by the local endpoint."""
    tools = request.get("tools")
    return (
        [item for item in tools if isinstance(item, dict)]
        if isinstance(tools, list)
        else []
    )
