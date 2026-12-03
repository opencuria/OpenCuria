"""Real Claude CLI fixtures: a local SSE model endpoint and workspace bridge."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid
from collections.abc import Callable
from functools import cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import claude_agent_sdk
from aiohttp import web
from claude_agent_sdk.types import SyncHookJSONOutput
from mcp.server.lowlevel.server import RequestContext, request_ctx
from mcp.types import CallToolRequest, CallToolRequestParams, RequestParams
from pydantic import BaseModel

from apps.harness.access.file_types import FileContent
from apps.harness.agents.definitions import get_agent
from apps.harness.contracts.engine import RunOptions
from apps.harness.engines.catalog import (
    CLAUDE_AGENT_SDK_VERSION,
    CLAUDE_CODE_CLI_VERSION,
)
from apps.harness.engines.claude.engine import ClaudeEngine, ClaudeSession
from apps.harness.engines.claude.hooks import ClaudeToolHooks
from apps.harness.engines.claude.permissionbridge import PermissionBridge, ToolPolicy
from apps.harness.engines.shared.observers import EngineObservers
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.providers.base import LLMMessage
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import Tool, ToolContext, ToolRegistry, ToolResult

BUNDLED_CLAUDE = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude"


@cache
def require_pinned_cli() -> None:
    """Fail, rather than silently skip contracts, if SDK and runner pins drift."""
    assert claude_agent_sdk.__version__ == CLAUDE_AGENT_SDK_VERSION
    assert BUNDLED_CLAUDE.is_file(), "Pinned SDK CLI is unavailable"
    version = subprocess.check_output(
        [str(BUNDLED_CLAUDE), "--version"], text=True, timeout=15
    )
    assert version.split()[0] == CLAUDE_CODE_CLI_VERSION


class FakeProcessStream:
    """Workspace-byte-stream adapter for a local bundled Claude CLI process."""

    def __init__(
        self,
        process: asyncio.subprocess.Process,
        *,
        guest_root: Path,
        remote_config_dir: str,
        local_config_dir: str,
    ) -> None:
        self.process = process
        self.guest_workspace = str(guest_root / "workspace").encode()
        self.guest_config = local_config_dir.encode()
        self.remote_config = remote_config_dir.encode()
        self.stderr = b""
        self.frames: list[dict[str, Any]] = []
        self._stderr = asyncio.create_task(self._drain_stderr())

    async def _drain_stderr(self) -> None:
        if self.process.stderr is not None:
            self.stderr = await self.process.stderr.read()

    async def receive(self) -> bytes:
        assert self.process.stdout is not None
        line = await self.process.stdout.readline()
        if not line:
            return b""
        frame = json.loads(line)
        self.frames.append(frame)
        if frame.get("type") == "transcript_mirror":
            path = str(frame.get("filePath") or "")
            local = self.guest_config.decode()
            if path.startswith(local + "/"):
                frame["filePath"] = self.remote_config.decode() + path[len(local) :]
        return json.dumps(frame, ensure_ascii=False).encode() + b"\n"

    async def send(self, data: bytes) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(data)
        await self.process.stdin.drain()

    async def send_eof(self) -> None:
        if self.process.stdin is not None and not self.process.stdin.is_closing():
            self.process.stdin.close()
            await self.process.stdin.wait_closed()

    async def wait_closed(self) -> int | None:
        return await self.process.wait()

    async def aclose(self) -> None:
        if self.process.returncode is None:
            self.process.kill()
            await self.process.wait()
        await self._stderr


class FixtureSessionStore:
    """In-memory transcript mirror used by real CLI fresh/resume tests."""

    def __init__(self) -> None:
        self.entries: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        self.load_calls: list[tuple[str, str, str]] = []

    @staticmethod
    def _key(key: dict[str, Any]) -> tuple[str, str, str]:
        return (
            str(key.get("project_key") or ""),
            str(key.get("session_id") or ""),
            str(key.get("subpath") or ""),
        )

    async def append(self, key: dict[str, Any], entries: list[dict[str, Any]]) -> None:
        self.entries.setdefault(self._key(key), []).extend(entries)

    async def load(self, key: dict[str, Any]) -> list[dict[str, Any]] | None:
        normalized = self._key(key)
        self.load_calls.append(normalized)
        entries = self.entries.get(normalized)
        return list(entries) if entries is not None else None

    async def list_subkeys(self, _key: dict[str, Any]) -> list[str]:
        return []


class LocalSseWorkspaceAccessor:
    """Only fake runner boundary; the actual pinned SDK/CLI are used."""

    def __init__(self, root: Path, base_env: dict[str, str]) -> None:
        self.workspace_id = str(uuid.uuid4())
        self.root = root
        self.base_env = dict(base_env)
        self.commands: list[list[str]] = []
        self.opened: list[dict[str, Any]] = []
        self.lease_epoch = str(uuid.uuid4())
        self._files: dict[str, bytes] = {}
        self.project_key = ""
        self._remote_files: dict[str, bytes] = {}
        self.managed_processes: list[dict[str, Any]] = []

    def guest_path(self, path: str) -> Path:
        workspace_root = self.root / "workspace"
        if path == "/workspace":
            return workspace_root
        if path.startswith("/workspace/"):
            return workspace_root / path.removeprefix("/workspace/")
        if path == str(self.root / "guest"):
            return workspace_root
        if path.startswith(str(self.root / "guest") + "/"):
            return workspace_root / path.removeprefix(str(self.root / "guest") + "/")
        return Path(path)

    async def exec_wait(
        self,
        command: list[str],
        workdir: str = "/workspace",
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> Any:
        argv = [str(item) for item in command]
        self.commands.append(argv)
        if argv[:2] == ["mkdir", "-p"]:
            self.guest_path(argv[2]).mkdir(parents=True, exist_ok=True)
            return SimpleNamespace(exit_code=0, stdout="", stderr="")
        if len(argv) >= 5 and argv[:2] == ["python3", "-c"]:
            base, target = self.guest_path(argv[-2]), self.guest_path(argv[-1])
            if target != base and base not in target.parents:
                return SimpleNamespace(exit_code=2, stdout="", stderr="")
            for component in target.relative_to(base).parts:
                base = base / component
                if base.is_symlink():
                    return SimpleNamespace(exit_code=3, stdout="", stderr="")
                base.mkdir(mode=0o700, parents=True, exist_ok=True)
                base.chmod(0o700)
            return SimpleNamespace(exit_code=0, stdout="", stderr="")
        raise AssertionError(f"Unexpected fixture command: {argv!r}")

    def real_path(self, path: str) -> Path:
        return self.guest_path(path)

    async def read_file_no_follow(
        self, path: str, max_size: int | None = None
    ) -> FileContent:
        from apps.harness.access.safe_files import read_file_no_follow

        return await read_file_no_follow(
            self, path, max_size=max_size, root="/workspace"
        )

    async def write_file(self, path: str, content: bytes, mode: int = 0o644) -> None:
        target = self.real_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(bytes(content))
        target.chmod(mode)
        if path.startswith("/workspace/.opencuria/"):
            self._remote_files[path] = bytes(content)
        elif path.startswith("/workspace/"):
            self._files[path] = bytes(content)
            relative = path.removeprefix("/workspace/")
            self._remote_files[f"/workspace/{relative}"] = bytes(content)

    async def read_file(self, path: str, max_size: int | None = None) -> FileContent:
        if path in self._files:
            return FileContent(content=self._files[path], size=len(self._files[path]))
        if path in self._remote_files:
            if path == "/workspace/approved-note.txt":
                candidate = self.real_path(path)
                content = (
                    candidate.read_bytes()
                    if candidate.is_file()
                    else self._remote_files[path]
                )
            else:
                content = self._remote_files[path]
            if max_size is not None:
                content = content[:max_size]
            return FileContent(
                content=content,
                size=len(self._remote_files[path]),
                truncated=len(content) < len(self._remote_files[path]),
            )
        target = self.real_path(path)
        if target.is_file():
            content = target.read_bytes()
        else:
            raise FileNotFoundError(path)
        full_size = len(content)
        if max_size is not None:
            content = content[:max_size]
        return FileContent(
            content=content, size=full_size, truncated=len(content) < full_size
        )

    async def desktop_action(
        self,
        action: str,
        args: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        if action == "binding":
            return {
                "ok": True,
                "epoch": self.lease_epoch,
                "display": ":1",
                "xauthority": "/root/.Xauthority",
            }
        if action == "reserve":
            return {"ok": True, "epoch": self.lease_epoch, "lease_state": "reserved"}
        if action == "release":
            return {"ok": True, "lease_state": "released"}
        if action == "renew":
            return {"ok": True, "lease_state": "reserved"}
        raise AssertionError(f"Unexpected lease action {action!r}")

    async def open_process(
        self,
        command: list[str],
        workdir: str = "/workspace",
        env: dict[str, str] | None = None,
        timeout: float | None = None,
        *,
        owner: dict[str, str] | None = None,
    ) -> FakeProcessStream:
        argv = list(command)
        if argv[:2] == ["python3", "-c"] or argv[:3] == ["python3", "-u", "-c"]:
            assert env in (None, {})
            assert len(argv) >= 5
            original = list(argv)
            argv[0] = sys.executable
            path_index = argv.index("-c") + 2
            argv[path_index] = str(self.guest_path(argv[path_index]))
            argv[path_index + 1] = str(self.guest_path(argv[path_index + 1]))
            cwd = self.guest_path(workdir)
            cwd.mkdir(parents=True, exist_ok=True)
            self.managed_processes.append(
                {
                    "argv": original,
                    "workdir": workdir,
                    "env": dict(env or {}),
                }
            )
            process = await asyncio.create_subprocess_exec(
                *argv,
                cwd=cwd,
                env={},
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=16 * 1024 * 1024,
            )
            return FakeProcessStream(
                process,
                guest_root=self.root,
                remote_config_dir="",
                local_config_dir="",
            )
        assert argv[0] == "/opt/opencuria/runtimes/claude-agent/2.1.321/claude"
        argv[0] = str(BUNDLED_CLAUDE)
        argv = [
            str(self.guest_path(item))
            if item.startswith("/workspace/.opencuria/")
            else item
            for item in argv
        ]
        remote_env = {**self.base_env, **(env or {})}
        remote_env["TMPDIR"] = str(self.root / "tmp")
        # Mirror and restore retain the guest project key despite the local cwd.
        remote_env["CLAUDE_CODE_PROJECT_DIR_NAME"] = "-workspace"
        Path(remote_env["TMPDIR"]).mkdir(parents=True, exist_ok=True)
        guest_cwd = str(self.guest_path(workdir))
        if guest_cwd.startswith(str(self.root / "workspace")):
            remote_env["PWD"] = guest_cwd
        guest_config = str(remote_env.get("CLAUDE_CONFIG_DIR") or "")
        remote_config = guest_config
        if "CLAUDE_CONFIG_DIR" in remote_env and remote_env[
            "CLAUDE_CONFIG_DIR"
        ].startswith("/workspace/"):
            remote_env["CLAUDE_CONFIG_DIR"] = str(
                self.guest_path(remote_env["CLAUDE_CONFIG_DIR"])
            )
        guest_cwd = self.guest_path(workdir)
        guest_cwd.mkdir(parents=True, exist_ok=True)
        if not self.project_key:
            from claude_agent_sdk import project_key_for_directory

            self.project_key = project_key_for_directory(str(guest_cwd))
        cwd = guest_cwd
        self.opened.append(
            {
                "argv": argv,
                "cwd": str(cwd),
                "guest_cwd": str(guest_cwd),
                "env": dict(remote_env),
                "owner": owner,
            }
        )
        process = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            env=remote_env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=16 * 1024 * 1024,
        )
        stream = FakeProcessStream(
            process,
            guest_root=self.root,
            remote_config_dir=remote_config,
            local_config_dir=str(self.guest_path(guest_config)),
        )
        self.opened[-1]["stream"] = stream
        return stream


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
    return b"".join(
        [
            api_message_start(f"msg-{tool_id}"),
            sse(
                "content_block_start",
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {
                        "type": "tool_use",
                        "id": tool_id,
                        "name": name,
                        "input": {},
                    },
                },
            ),
            sse(
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {
                        "type": "input_json_delta",
                        "partial_json": json.dumps(arguments),
                    },
                },
            ),
            sse("content_block_stop", {"type": "content_block_stop", "index": 0}),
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


async def run_local_cli_fixture(
    tmp_path: Path,
    *,
    tool_name: str,
    tool_arguments: dict[str, Any],
    tools: ToolRegistry,
    evaluator: PermissionEvaluator | None = None,
    mode: str = "build",
    prompt: str = "Use the available test tool, then answer fixture.",
    store: FixtureSessionStore | None = None,
    session_id: str | None = None,
    external_session_id: str = "",
    cwd: str | None = None,
    sdk_config_dir: str | None = None,
    history: list[LLMMessage] | None = None,
    fixture_files: dict[str, bytes] | None = None,
    permission_response: str = "once",
    steering: Any | None = None,
    question_hook: Any | None = None,
    execution_environment: dict[str, str] | None = None,
    effort: str = "high",
    responder: Callable[[dict[str, Any], int], bytes] | None = None,
    child_events: list[tuple[str, dict[str, Any]]] | None = None,
    emit_delay: float = 0.0,
    refresh_plugins: Callable[[], Any] | None = None,
) -> tuple[
    Any,
    list[dict[str, Any]],
    list[str],
    list[dict[str, Any]],
    list[dict[str, Any]],
    FixtureSessionStore,
    LocalSseWorkspaceAccessor,
]:
    """Run the actual pinned SDK CLI against an in-process local SSE endpoint."""
    requests: list[dict[str, Any]] = []
    sent_tool = False

    async def messages(request: web.Request) -> web.StreamResponse:
        nonlocal sent_tool
        payload = await request.json()
        requests.append(payload)
        response = web.StreamResponse(
            status=200,
            headers={"content-type": "text/event-stream", "cache-control": "no-cache"},
        )
        await response.prepare(request)
        available = {str(item.get("name") or "") for item in payload.get("tools") or []}
        fixture = tool_name.removeprefix("mcp__opencuria__")
        can_call = tool_name in available or any(
            name == fixture or name.endswith("__" + fixture) for name in available
        )
        if responder is not None:
            body = responder(payload, len(requests))
        elif tool_name and not sent_tool and can_call:
            sent_tool = True
            body = api_tool_message(tool_name, f"call-{len(requests)}", tool_arguments)
        else:
            body = api_final_message()
        await response.write(body)
        await response.write_eof()
        return response

    app = web.Application(client_max_size=16 * 1024 * 1024)
    app.router.add_post("/v1/messages", messages)
    server = web.AppRunner(app)
    await server.setup()
    site = web.TCPSite(server, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    accessor = LocalSseWorkspaceAccessor(
        tmp_path,
        {
            "HOME": str(tmp_path),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "CLAUDE_CONFIG_DIR": sdk_config_dir
            or f"/workspace/.opencuria/harness/claude/{uuid.uuid4()}/config",
            "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}",
            "MCP_TIMEOUT": "20000",
        },
    )
    for relative, content in (fixture_files or {}).items():
        target = accessor.guest_path(f"/workspace/{relative}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        accessor._files[f"/workspace/{relative}"] = bytes(content)
        accessor._remote_files[f"/workspace/{relative}"] = bytes(content)
    emitted: list[dict[str, Any]] = []
    questions: list[str] = []
    permissions: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        emitted.append(event)
        if emit_delay:
            # Persisting and fanning out each event takes time in production.
            await asyncio.sleep(emit_delay)

    async def on_question(**kwargs: Any) -> list[str]:
        questions.append(str(kwargs.get("call_id") or ""))
        if question_hook is not None:
            await question_hook()
        return ["fixture answer"]

    async def on_permission(**kwargs: Any) -> str:
        permissions.append(dict(kwargs))
        return permission_response

    async def on_child_event(parent_tool_use_id: str, event: dict[str, Any]) -> None:
        if child_events is not None:
            child_events.append((parent_tool_use_id, event))

    fixture_store = store or FixtureSessionStore()
    if execution_environment is not None:
        from apps.harness.access.environment import ExecutionEnvironmentAccessor

        accessor = ExecutionEnvironmentAccessor(accessor, execution_environment)
    engine = ClaudeEngine(
        tools=tools,
        accessor=accessor,
        observers=EngineObservers(emit=emit, on_child_event=on_child_event),
        evaluator=evaluator,
        session=ClaudeSession(
            auth_env={"ANTHROPIC_API_KEY": "sk-ant-test-fixture-only"},
            external_session_id=external_session_id,
            session_store=fixture_store,
            effort=effort,
            artifact_ensurer=lambda *_args: asyncio.sleep(
                0,
                result={
                    "ok": True,
                    "path": "/opt/opencuria/runtimes/claude-agent/2.1.321/claude",
                },
            ),
        ),
    )
    from apps.harness.contracts.engine import RunOptions

    options = RunOptions(
        session_id=session_id or str(uuid.uuid4()),
        workspace_id=accessor.workspace_id,
        cwd=cwd or "/workspace",
        history=history or [],
        on_question=on_question,
        on_permission=on_permission,
        steering=steering,
        refresh_plugins=refresh_plugins,
    )
    try:
        result = await asyncio.wait_for(
            engine.run(
                prompt, "plan" if mode == "plan" else "build", "sonnet", mode, options
            ),
            timeout=60,
        )
    finally:
        await server.cleanup()
    return result, emitted, questions, requests, permissions, fixture_store, accessor


class PersistNoteArgs(BaseModel):
    """Arguments accepted by the bridge test MCP tool."""

    text: str


class PersistNoteTool(Tool):
    """Record dispatched raw arguments and call IDs without side effects."""

    name = "mcp_fixture_persist"
    original_name = "persist_note"
    permission_key = "fixture.persist_note"
    description = "Persist one fixture note."
    args_schema = PersistNoteArgs

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def title(self, args: BaseModel) -> str:
        return "Persist fixture note"

    async def execute(
        self, args: BaseModel | dict[str, Any], ctx: ToolContext
    ) -> ToolResult:
        validated = self.coerce_args(args)
        assert isinstance(validated, PersistNoteArgs)
        self.calls.append((validated.text, ctx.call_id))
        await asyncio.sleep(0)
        return ToolResult(output=f"stored {validated.text}")


def bridge_case(
    accessor: Any,
    *,
    agent: str = "build",
    mode: str = "build",
    evaluator: PermissionEvaluator | None = None,
    on_permission: Any = None,
    registry: ToolRegistry | None = None,
    auto_approve: bool = False,
) -> tuple[ClaudeEngine, PermissionBridge, RunOptions, list[dict[str, Any]]]:
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    tools = registry or default_tool_registry()
    engine = ClaudeEngine(
        tools=tools,
        accessor=accessor,
        observers=EngineObservers(emit=emit),
        session=ClaudeSession(auth_env={"ANTHROPIC_API_KEY": "fixture-secret-token"}),
        evaluator=evaluator,
    )
    options = RunOptions(
        session_id="permission-bridge-test",
        workspace_id=accessor.workspace_id,
        on_permission=on_permission,
        auto_approve=auto_approve,
        max_depth=2,
    )
    definition = get_agent(agent)
    bridge = PermissionBridge(
        ToolPolicy(
            tools=tools,
            evaluator=engine.evaluator,
            agent=definition,
            mode=mode,
            max_depth=options.max_depth,
        ),
        options=options,
        engine=engine,
    )
    # Set the exact per-run state normally installed by ClaudeEngine.run(); no
    # SDK process or run-loop is needed for direct hook/handler tests.
    engine._options = options
    engine._agent = definition
    engine._bridge = bridge
    engine._mode = mode
    engine.managed_skill_names = {"selected-skill"}
    return engine, bridge, options, events


def permission_decision(result: SyncHookJSONOutput) -> object:
    """Return the PreToolUse permission decision of a hook result."""
    specific = dict(result.get("hookSpecificOutput") or {})
    return specific.get("permissionDecision")


def pre_hook(bridge: PermissionBridge, engine: ClaudeEngine):
    return ClaudeToolHooks(bridge, engine).pre_tool_use


def post_hook(bridge: PermissionBridge, engine: ClaudeEngine):
    return ClaudeToolHooks(bridge, engine).post_tool_use


def request_meta(tool_use_id: str, *, nested: bool = False) -> RequestParams.Meta:
    if nested:
        return RequestParams.Meta(claudecode={"toolUseId": tool_use_id})
    return RequestParams.Meta(**{"claudecode/toolUseId": tool_use_id})


async def call_sdk_handler(
    handler: Any,
    tool_name: str,
    arguments: dict[str, Any],
    tool_use_id: str,
    *,
    nested_meta: bool = False,
) -> dict[str, Any]:
    """Invoke the SDK-registered MCP handler with real MCP request metadata."""
    request = CallToolRequest(
        params=CallToolRequestParams(
            name=tool_name,
            arguments=arguments,
            _meta=request_meta(tool_use_id, nested=nested_meta),
        )
    )
    context = RequestContext(
        request_id=tool_use_id,
        meta=request.params.meta,
        session=None,
        lifespan_context=None,
        request=request,
    )
    token = request_ctx.set(context)
    try:
        return await handler(arguments)
    finally:
        request_ctx.reset(token)
