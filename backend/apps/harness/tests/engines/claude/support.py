"""Real Claude CLI fixtures: a local SSE model endpoint and workspace bridge."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, NamedTuple, TypedDict, Unpack

import anyio
import claude_agent_sdk
from aiohttp import web
from claude_agent_sdk import project_key_for_directory
from claude_agent_sdk.types import (
    SessionKey,
    SessionListSubkeysKey,
    SessionStore,
    SessionStoreEntry,
    SyncHookJSONOutput,
)
from mcp.server.lowlevel.server import request_ctx
from mcp.server.models import InitializationOptions
from mcp.server.session import ServerSession
from mcp.shared.context import RequestContext
from mcp.shared.message import SessionMessage
from mcp.types import (
    CallToolRequest,
    CallToolRequestParams,
    RequestParams,
    ServerCapabilities,
)
from pydantic import BaseModel
from typing_extensions import override

from apps.harness.access.base import ExecResult, ProcessProfile, WorkspaceByteStream
from apps.harness.access.file_types import FileContent
from apps.harness.agents.definitions import get_agent
from apps.harness.contracts.engine import RunOptions, RunResult
from apps.harness.contracts.steering import SteeringChannel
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
from apps.harness.tests.fakes import FakeAccessor
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import Tool, ToolContext, ToolRegistry, ToolResult

BUNDLED_CLAUDE = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude"


_VERIFIED_CLI: list[str] = []


async def require_pinned_cli() -> None:
    """Fail, rather than silently skip contracts, if SDK and runner pins drift."""
    if _VERIFIED_CLI:
        return
    assert claude_agent_sdk.__version__ == CLAUDE_AGENT_SDK_VERSION
    assert await asyncio.to_thread(BUNDLED_CLAUDE.is_file), (
        "Pinned SDK CLI is unavailable"
    )
    process = await asyncio.create_subprocess_exec(
        str(BUNDLED_CLAUDE), "--version", stdout=asyncio.subprocess.PIPE
    )
    output, _ = await asyncio.wait_for(process.communicate(), 15)
    version = output.decode()
    assert version.split()[0] == CLAUDE_CODE_CLI_VERSION
    _VERIFIED_CLI.append(version)


class LocalProcessStream(WorkspaceByteStream):
    """A local subprocess behind the runner's process stream contract."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        super().__init__("local", uuid.uuid4().hex)
        self.process = process

    @override
    async def receive(self) -> bytes:
        assert self.process.stdout is not None
        return await self.process.stdout.read(64 * 1024)

    @override
    async def send(self, data: bytes) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(data)
        await self.process.stdin.drain()

    @override
    async def send_eof(self) -> None:
        if self.process.stdin is not None and not self.process.stdin.is_closing():
            self.process.stdin.close()
            await self.process.stdin.wait_closed()

    @override
    async def wait_closed(self) -> int | None:
        return await self.process.wait()

    @override
    async def aclose(self) -> None:
        if self.process.returncode is None:
            self.process.kill()
            await self.process.wait()


class FakeProcessStream(LocalProcessStream):
    """Workspace-byte-stream adapter for a local bundled Claude CLI process."""

    def __init__(
        self,
        process: asyncio.subprocess.Process,
        *,
        guest_root: Path,
        remote_config_dir: str,
        local_config_dir: str,
    ) -> None:
        super().__init__(process)
        self.guest_workspace = str(guest_root / "workspace").encode()
        self.guest_config = local_config_dir.encode()
        self.remote_config = remote_config_dir.encode()
        self.stderr = b""
        self.frames: list[dict[str, Any]] = []
        self._stderr = asyncio.create_task(self._drain_stderr())

    async def _drain_stderr(self) -> None:
        if self.process.stderr is not None:
            self.stderr = await self.process.stderr.read()

    @override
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

    @override
    async def aclose(self) -> None:
        await super().aclose()
        await self._stderr


class FixtureSessionStore(SessionStore):
    """In-memory transcript mirror used by real CLI fresh/resume tests."""

    # Optional operations stay absent: the SDK detects the Protocol defaults.
    list_sessions = SessionStore.list_sessions
    list_session_summaries = SessionStore.list_session_summaries
    delete = SessionStore.delete

    def __init__(self) -> None:
        self.entries: dict[tuple[str, str, str], list[SessionStoreEntry]] = {}
        self.load_calls: list[tuple[str, str, str]] = []

    @staticmethod
    def _key(key: SessionKey) -> tuple[str, str, str]:
        return (
            str(key.get("project_key") or ""),
            str(key.get("session_id") or ""),
            str(key.get("subpath") or ""),
        )

    @override
    async def append(self, key: SessionKey, entries: list[SessionStoreEntry]) -> None:
        self.entries.setdefault(self._key(key), []).extend(entries)

    @override
    async def load(self, key: SessionKey) -> list[SessionStoreEntry] | None:
        normalized = self._key(key)
        self.load_calls.append(normalized)
        entries = self.entries.get(normalized)
        return list(entries) if entries is not None else None

    @override
    async def list_subkeys(self, key: SessionListSubkeysKey) -> list[str]:
        return []


class LocalSseWorkspaceAccessor(FakeAccessor):
    """Only fake runner boundary; the actual pinned SDK/CLI are used."""

    def __init__(self, root: Path, base_env: dict[str, str]) -> None:
        super().__init__(str(uuid.uuid4()))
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

    @override
    async def exec_wait(
        self,
        command: list[str] | str,
        workdir: str = "/workspace",
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> ExecResult:
        assert isinstance(command, list)
        argv = [str(item) for item in command]
        self.commands.append(argv)
        if argv[:2] == ["mkdir", "-p"]:
            self.guest_path(argv[2]).mkdir(parents=True, exist_ok=True)
            return ExecResult(exit_code=0)
        if len(argv) >= 5 and argv[:2] == ["python3", "-c"]:
            return ExecResult(exit_code=self._safe_mkdir(argv[-2], argv[-1]))
        raise AssertionError(f"Unexpected fixture command: {argv!r}")

    def _safe_mkdir(self, root: str, path: str) -> int:
        """Emulate the managed mkdir program: 2 outside root, 3 on a symlink."""
        base, target = self.guest_path(root), self.guest_path(path)
        if target != base and base not in target.parents:
            return 2
        for component in target.relative_to(base).parts:
            base = base / component
            if base.is_symlink():
                return 3
            base.mkdir(mode=0o700, parents=True, exist_ok=True)
            base.chmod(0o700)
        return 0

    def real_path(self, path: str) -> Path:
        return self.guest_path(path)

    def seed_file(self, path: str, content: bytes) -> None:
        """Make *path* readable as a workspace file before the run starts."""
        self._files[path] = bytes(content)
        self._remote_files[path] = bytes(content)

    @override
    async def read_file_no_follow(
        self, path: str, max_size: int | None = None
    ) -> FileContent:
        from apps.harness.access.safe_files import read_file_no_follow

        return await read_file_no_follow(
            self, path, max_size=max_size, root="/workspace"
        )

    @override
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

    @override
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

    @override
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

    @override
    async def open_process(
        self,
        command: list[str],
        workdir: str = "/workspace",
        env: dict[str, str] | None = None,
        timeout: float | None = None,
        *,
        owner: dict[str, str] | None = None,
        process_profile: ProcessProfile | None = None,
    ) -> FakeProcessStream:
        argv = list(command)
        if argv[:2] == ["python3", "-c"] or argv[:3] == ["python3", "-u", "-c"]:
            return await self._open_helper(argv, workdir, env)
        assert argv[0] == "/opt/opencuria/runtimes/claude-agent/2.1.321/claude"
        return await self._open_cli(argv, workdir, env, owner)

    async def _open_helper(
        self, argv: list[str], workdir: str, env: dict[str, str] | None
    ) -> FakeProcessStream:
        """Run a managed-state helper program locally with an empty environment."""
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
            {"argv": original, "workdir": workdir, "env": dict(env or {})}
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
            process, guest_root=self.root, remote_config_dir="", local_config_dir=""
        )

    def _cli_env(self, env: dict[str, str] | None, workdir: str) -> dict[str, str]:
        """Return the local CLI environment for a guest launch environment."""
        remote_env = {**self.base_env, **(env or {})}
        remote_env["TMPDIR"] = str(self.root / "tmp")
        # Mirror and restore retain the guest project key despite the local cwd.
        remote_env["CLAUDE_CODE_PROJECT_DIR_NAME"] = "-workspace"
        Path(remote_env["TMPDIR"]).mkdir(parents=True, exist_ok=True)
        guest_cwd = str(self.guest_path(workdir))
        if guest_cwd.startswith(str(self.root / "workspace")):
            remote_env["PWD"] = guest_cwd
        if remote_env.get("CLAUDE_CONFIG_DIR", "").startswith("/workspace/"):
            remote_env["CLAUDE_CONFIG_DIR"] = str(
                self.guest_path(remote_env["CLAUDE_CONFIG_DIR"])
            )
        return remote_env

    async def _open_cli(
        self,
        argv: list[str],
        workdir: str,
        env: dict[str, str] | None,
        owner: dict[str, str] | None,
    ) -> FakeProcessStream:
        """Run the bundled CLI locally in place of the runner's artifact."""
        argv[0] = str(BUNDLED_CLAUDE)
        argv = [
            str(self.guest_path(item))
            if item.startswith("/workspace/.opencuria/")
            else item
            for item in argv
        ]
        guest_config = str(
            {**self.base_env, **(env or {})}.get("CLAUDE_CONFIG_DIR") or ""
        )
        remote_env = self._cli_env(env, workdir)
        cwd = self.guest_path(workdir)
        cwd.mkdir(parents=True, exist_ok=True)
        if not self.project_key:
            self.project_key = project_key_for_directory(str(cwd))
        self.opened.append(
            {
                "argv": argv,
                "cwd": str(cwd),
                "guest_cwd": str(cwd),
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
            remote_config_dir=guest_config,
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


class CliFixtureOptions(TypedDict, total=False):
    """Optional settings of one real-CLI fixture run."""

    evaluator: PermissionEvaluator | None
    mode: str
    prompt: str
    store: FixtureSessionStore
    session_id: str
    external_session_id: str
    cwd: str
    fixture_files: dict[str, bytes]
    permission_response: str
    steering: SteeringChannel
    question_hook: Callable[[], Awaitable[None]]
    effort: str
    #: Builds the model's answer to request number n (1-based).
    responder: Callable[[dict[str, Any], int], bytes]
    child_events: list[tuple[str, dict[str, Any]]]
    #: Seconds each emitted event takes to persist (production fan-out).
    emit_delay: float
    history: list[LLMMessage]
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
    store: FixtureSessionStore
    accessor: LocalSseWorkspaceAccessor


class _FakeAnthropic:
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
        return self.options.get("permission_response", "once")

    async def on_child_event(
        self, parent_tool_use_id: str, event: dict[str, Any]
    ) -> None:
        if (child_events := self.options.get("child_events")) is not None:
            child_events.append((parent_tool_use_id, event))


async def _pinned_cli_artifact(*_args: object) -> dict[str, Any]:
    return {"ok": True, "path": "/opt/opencuria/runtimes/claude-agent/2.1.321/claude"}


def _cli_workspace(
    tmp_path: Path, port: int, files: dict[str, bytes]
) -> LocalSseWorkspaceAccessor:
    """Return the fixture workspace with its CLI environment and files."""
    (tmp_path / "workspace").mkdir(parents=True, exist_ok=True)
    accessor = LocalSseWorkspaceAccessor(
        tmp_path,
        {
            "HOME": str(tmp_path),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "CLAUDE_CONFIG_DIR": f"/workspace/.opencuria/harness/claude/{uuid.uuid4()}/config",
            "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}",
            "MCP_TIMEOUT": "20000",
        },
    )
    for relative, content in files.items():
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
    model = _FakeAnthropic(tool_name, tool_arguments, options)
    server, port = await model.serve()
    accessor = _cli_workspace(tmp_path, port, options.get("fixture_files", {}))
    observers = _CliObservers(options)
    store = options.get("store") or FixtureSessionStore()
    engine = ClaudeEngine(
        tools=tools,
        accessor=accessor,
        observers=EngineObservers(
            emit=observers.emit, on_child_event=observers.on_child_event
        ),
        evaluator=options.get("evaluator"),
        session=ClaudeSession(
            auth_env={"ANTHROPIC_API_KEY": "sk-ant-test-fixture-only"},
            external_session_id=options.get("external_session_id", ""),
            session_store=store,
            effort=options.get("effort", "high"),
            artifact_ensurer=_pinned_cli_artifact,
        ),
    )
    run_options = RunOptions(
        session_id=options.get("session_id") or str(uuid.uuid4()),
        workspace_id=accessor.workspace_id,
        cwd=options.get("cwd") or "/workspace",
        history=options.get("history", []),
        on_question=observers.on_question,
        on_permission=observers.on_permission,
        steering=options.get("steering"),
        refresh_plugins=options.get("refresh_plugins"),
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
        store,
        accessor,
    )


DEFAULT_CLI_PROMPT = "Use the available test tool, then answer fixture."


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
        return RequestParams.Meta.model_validate(
            {"claudecode": {"toolUseId": tool_use_id}}
        )
    return RequestParams.Meta.model_validate({"claudecode/toolUseId": tool_use_id})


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
    with _idle_server_session() as session:
        context: RequestContext[ServerSession, Any, Any] = RequestContext(
            request_id=tool_use_id,
            meta=request.params.meta,
            session=session,
            lifespan_context=None,
            request=request,
        )
        token = request_ctx.set(context)
        try:
            return await handler(arguments)
        finally:
            request_ctx.reset(token)


@contextmanager
def _idle_server_session() -> Generator[ServerSession]:
    """A real, never-started MCP server session (handlers read only metadata)."""
    send_in, receive_in = anyio.create_memory_object_stream[SessionMessage | Exception](
        0
    )
    send_out, receive_out = anyio.create_memory_object_stream[SessionMessage](0)
    try:
        yield ServerSession(
            receive_in,
            send_out,
            InitializationOptions(
                server_name="fixture",
                server_version="1",
                capabilities=ServerCapabilities(),
            ),
        )
    finally:
        for stream in (send_in, receive_in, send_out, receive_out):
            stream.close()
