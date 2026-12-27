"""Pinned Codex runtime fixtures: local accessor, fake Responses endpoint, streams."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import os
import shutil
import signal
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, TypedDict, Unpack

import pytest
from aiohttp import web
from typing_extensions import override

from apps.harness.access.base import (
    ExecResult,
    RunnerAccessorError,
    WorkspaceAccessor,
    WorkspaceByteStream,
)
from apps.harness.access.file_types import FileContent
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.contracts.engine import RunOptions, RunResult
from apps.harness.contracts.message_skills import NO_MESSAGE_SKILLS, MessageSkills
from apps.harness.contracts.runs import NewSession
from apps.harness.contracts.steering import SteeringChannel
from apps.harness.engines.codex.auth import CodexAuthConfiguration
from apps.harness.engines.codex.engine import CodexEngine
from apps.harness.engines.codex.session_store import (
    home_for,
    validate_snapshot,
)
from apps.harness.engines.codex.turn import CodexSession
from apps.harness.engines.shared.observers import (
    BindingCallback,
    ChildEventCallback,
    EmitCallback,
    EngineObservers,
)
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.providers.base import LLMMessage
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import ToolRegistry
from apps.harness.tools.files import WriteTool
from apps.plugins.services.skill_documents import SkillPackage
from tests.apps.harness.support.fakes import FakeAccessor

PINNED = Path(
    os.environ.get(
        "OPENCURIA_TEST_CODEX_BINARY",
        Path(__file__).resolve().parents[6]
        / ".opencuria/codex-test-runtime/package/bin/codex-app-server",
    )
)


def responses_stream(response_id: str, item: dict[str, Any]) -> web.Response:
    """Answer one Responses API call with *item* as its only streamed output."""
    events: list[dict[str, Any]] = [
        {
            "type": "response.created",
            "response": {"id": response_id, "status": "in_progress", "output": []},
        },
        {"type": "response.output_item.added", "output_index": 0, "item": item},
        {"type": "response.output_item.done", "output_index": 0, "item": item},
        {
            "type": "response.completed",
            "response": {
                "id": response_id,
                "status": "completed",
                "output": [item],
                "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
            },
        },
    ]
    return web.Response(
        text="".join(
            "event: " + e["type"] + "\ndata: " + json.dumps(e) + "\n\n" for e in events
        ),
        content_type="text/event-stream",
    )


def codex_engine(
    tools: ToolRegistry,
    accessor: WorkspaceAccessor | None = None,
    *,
    session: CodexSession,
    emit: EmitCallback | None = None,
    on_binding: BindingCallback | None = None,
    on_child_event: ChildEventCallback | None = None,
    evaluator: PermissionEvaluator | None = None,
) -> CodexEngine:
    """Build a Codex engine like the service runtime (in-memory workspace default)."""
    return CodexEngine(
        tools=tools,
        accessor=FakeAccessor() if accessor is None else accessor,
        session=session,
        observers=EngineObservers(
            emit=emit, on_binding=on_binding, on_child_event=on_child_event
        ),
        evaluator=evaluator,
    )


class McpWriteTool(WriteTool):
    """A registered MCP edit verifies the retained extension permission boundary."""

    name = "mcp_test_write"


def extension_registry() -> ToolRegistry:
    """Keep core tools in the registry, but advertise only CLI extensions."""
    registry = default_tool_registry()
    registry.register(McpWriteTool())
    return registry


class ByteStream(WorkspaceByteStream):
    """A local subprocess behind the runner's process stream contract."""

    def __init__(self, process: asyncio.subprocess.Process, root: Path) -> None:
        super().__init__("local", uuid.uuid4().hex)
        self.process = process
        self.root = root
        assert process.stderr is not None
        self.stderr = asyncio.create_task(process.stderr.read())

    @property
    def _stdin(self) -> asyncio.StreamWriter:
        assert self.process.stdin is not None
        return self.process.stdin

    @override
    async def send(self, data: bytes) -> None:
        root = str(self.root).encode()
        for guest, local in (
            (b'"cwd":"/workspace"', b'"cwd":"%b"' % root),
            (b'"cwds":["/workspace"]', b'"cwds":["%b"]' % root),
            (b"[ -e /workspace/", b"[ -e %b/" % root),
        ):
            data = data.replace(guest, local)
        self._stdin.write(data)
        await self._stdin.drain()

    @override
    async def receive(self) -> bytes:
        assert self.process.stdout is not None
        return await self.process.stdout.read(65536)

    @override
    async def send_eof(self) -> None:
        self._stdin.close()

    @override
    async def wait_closed(self) -> int | None:
        return await self.process.wait()

    def _group(self) -> list[int]:
        """Return the living processes of the group that the program leads."""
        members: list[int] = []
        for status in Path("/proc").glob("[0-9]*/stat"):
            try:
                state, _, group = status.read_text().rpartition(")")[2].split()[:3]
            except OSError:
                continue  # It ended meanwhile.
            if state != "Z" and int(group) == self.process.pid:
                members.append(int(status.parent.name))
        return members

    @override
    async def aclose(self) -> None:
        """End the program and, like a guest, everything that it started.

        Codex leaves a Git behind that still writes its plugins into the home.
        """
        self._stdin.close()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.process.wait(), 5)
        while members := self._group():
            for member in members:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(member, signal.SIGKILL)
            await asyncio.sleep(0.01)
        await self.process.wait()
        await self.stderr


def _snapshot_chunks(parent: Path, home: str) -> str:
    """Rewrite snapshot chunks with the guest home; return their checksum line."""
    chunks = sorted(
        parent.glob("snapshot-*.part"),
        key=lambda path: int(path.stem.split("-")[-1]),
    )
    record = json.loads(b"".join(chunk.read_bytes() for chunk in chunks))
    record["home"] = home
    data = json.dumps(record, separators=(",", ":")).encode()
    for chunk in chunks:
        chunk.unlink()
    size = 4 * 1024 * 1024
    for index, offset in enumerate(range(0, len(data), size)):
        (parent / f"snapshot-{index}.part").write_bytes(data[offset : offset + size])
    count = (len(data) + size - 1) // size
    return hashlib.sha256(data).hexdigest() + ":" + str(count)


class LocalAccessor(FakeAccessor):
    """The workspace as a local directory; processes run as local subprocesses."""

    def __init__(self, root: Path) -> None:
        super().__init__()
        self.root = root
        self.streams: list[ByteStream] = []
        self.opened: list[list[str]] = []
        self.actions: list[str] = []
        self.root.mkdir(parents=True)

    def path(self, path: str) -> Path:
        return (
            self.root / path.removeprefix("/workspace/")
            if path.startswith("/workspace/")
            else self.root
            if path == "/workspace"
            else Path(path)
        )

    @override
    async def read_file(self, path: str, max_size: int | None = None) -> FileContent:
        try:
            data = self.path(path).read_bytes()
        except FileNotFoundError:
            raise RunnerAccessorError("File not found") from None
        return FileContent(
            content=data[:max_size],
            size=len(data),
            truncated=max_size is not None and len(data) > max_size,
        )

    @override
    async def read_file_no_follow(
        self, path: str, max_size: int | None = None
    ) -> FileContent:
        return await self.read_file(path, max_size)

    @override
    async def write_file(self, path: str, content: bytes, mode: int = 0o644) -> None:
        p = self.path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
        p.chmod(mode)

    @override
    async def exec_wait(
        self,
        command: list[str] | str,
        workdir: str = "/workspace",
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> ExecResult:
        assert isinstance(command, list)
        # Local fixture emulates guest absolute path, preserving it in snapshots.
        argv = [x.replace("/workspace", str(self.root)) for x in command]
        if command[0] == "python3" and "restore" in command:
            home = self.path(command[5])
            target = home.parent / "restore.json"
            data = json.loads(target.read_bytes())
            data["home"] = str(home)
            target.write_text(json.dumps(data))
        process = await asyncio.create_subprocess_exec(
            *argv,
            cwd=self.root,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await process.communicate()
        assert process.returncode == 0, err.decode()
        stdout = out.replace(str(self.root).encode(), b"/workspace").decode()
        if command[0] == "python3" and "snapshot" in command:
            stdout = _snapshot_chunks(self.path(command[-1]).parent, command[-1])
        return ExecResult(
            exit_code=process.returncode, stdout=stdout, stderr=err.decode()
        )

    @override
    async def ensure_runtime_artifact(
        self, artifact_id: str, version: str
    ) -> dict[str, Any]:
        assert (artifact_id, version) == ("codex-agent", "0.179.0")
        return {"path": str(PINNED)}

    @override
    async def open_process(self, launch: ProcessStreamLaunch) -> ByteStream:
        command, workdir, owner = launch.command, launch.workdir, launch.owner
        if owner is None:
            # Managed helper programs (skill folders) run without a lease.
            assert command[:3] == ["python3", "-I", "-c"]
            process = await asyncio.create_subprocess_exec(
                *[x.replace("/workspace", str(self.root)) for x in command],
                cwd=self.root,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            return self.new_stream(process)
        env = launch.env or {}
        assert set(env) <= {
            "CODEX_HOME",
            "OPENCURIA_CODEX_API_KEY",
            "DISPLAY",
            "XAUTHORITY",
        }
        assert owner is not None
        assert owner["lease_id"]
        self.opened.append(command)
        home = self.path(env.get("CODEX_HOME", "/workspace/home/.codex"))
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=self.path(workdir),
            env={
                "HOME": str(self.root / "home"),
                "PATH": "/usr/bin:/bin",
                "CODEX_HOME": str(home),
                **{k: v for k, v in env.items() if k != "CODEX_HOME"},
            },
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        stream = self.new_stream(process)
        self.streams.append(stream)
        return stream

    def new_stream(self, process: asyncio.subprocess.Process) -> ByteStream:
        """Wrap one started process in its stream."""
        return ByteStream(process, self.root)

    @override
    async def desktop_action(
        self,
        action: str,
        args: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        self.actions.append(action)
        if action == "binding":
            return {
                "ok": True,
                "epoch": "test",
                "display": ":1",
                "xauthority": "/root/.Xauthority",
            }
        if action == "release":
            assert all(s.process.returncode is not None for s in self.streams)
            return {"ok": True, "lease_state": "released"}
        return {"ok": True, "epoch": "test", "lease_state": "reserved"}


class MemoryStore:
    """An in-memory checkpoint store with the production validation."""

    def __init__(self, *, fail_save: bool = False) -> None:
        self.entry: dict[str, Any] = {}
        self.fail_save = fail_save

    async def save(
        self, external_id: str, generation: str, snapshot: dict[str, Any]
    ) -> None:
        if self.fail_save:
            raise RuntimeError("Checkpoint storage unavailable")
        self.entry = {
            "uuid": generation,
            "generation": generation,
            "snapshot": snapshot,
        }

    async def load(self, external_id: str, home: str) -> dict[str, Any]:
        validate_snapshot(self.entry["snapshot"], home)
        return self.entry


class FixtureOptions(TypedDict, total=False):
    """What one pinned-runtime fixture run does (all optional)."""

    mode: str
    agent: str
    #: Tool the fake model calls first ("" answers without a tool call).
    tool: str
    args: dict[str, Any]
    #: Code-mode input instead of JSON arguments.
    code: str
    namespace: str
    evaluator: PermissionEvaluator | None
    resume: bool
    resume_modes: Sequence[tuple[str, str]]
    fail_checkpoint: bool
    fixture_files: dict[str, bytes]
    skills: Sequence[SkillPackage]
    #: Skills of the first prompt; resumed prompts select none.
    message_skills: MessageSkills
    registry: ToolRegistry
    code_mode_only: bool
    prompt: str
    history: list[LLMMessage]
    steering: SteeringChannel
    request_hook: Callable[[dict[str, Any]], Awaitable[None]]


#: result, events, accessor, model requests, permission requests and the bound
#: engine state of one fixture run.
FixtureResult = tuple[
    RunResult,
    list[dict[str, Any]],
    LocalAccessor,
    list[dict[str, Any]],
    list[dict[str, Any]],
    dict[str, Any],
]

CODE_MODE_MODEL = {
    "slug": "~test/model",
    "display_name": "Local code-mode-only model",
    "description": "Local test only",
    "base_instructions": "Use tools to complete the task.",
    "default_reasoning_level": "low",
    "supported_reasoning_levels": [],
    "shell_type": "shell_command",
    "tool_mode": "code_mode_only",
    "visibility": "list",
    "supported_in_api": True,
    "priority": 0,
    "supports_reasoning_summaries": False,
    "support_verbosity": False,
    "truncation_policy": {"mode": "tokens", "limit": 10000},
    "supports_parallel_tool_calls": True,
    "context_window": 32000,
    "experimental_supported_tools": [],
    "input_modalities": ["text", "image"],
}


class _FakeModel:
    """A loopback Responses API: tool call on odd turns, final answer on even."""

    def __init__(self, options: FixtureOptions) -> None:
        self.options = options
        self.requests: list[dict[str, Any]] = []
        self.calls = 0

    def _tool_call(self) -> dict[str, Any]:
        options, calls = self.options, self.calls
        item: dict[str, Any] = {
            "id": f"fc_{calls}",
            "type": "function_call",
            "call_id": f"call_{calls}",
            "name": options.get("tool", "mcp_test_write"),
            "arguments": json.dumps(
                options.get("args")
                or {"path": "note.txt", "content": "codex local test"}
            ),
        }
        if namespace := options.get("namespace"):
            item["namespace"] = namespace
        if (code := options.get("code")) is not None:
            item.update(type="custom_tool_call", input=code)
            del item["arguments"]
        return item

    def _answer(self) -> dict[str, Any]:
        return {
            "id": f"msg_{self.calls}",
            "type": "message",
            "role": "assistant",
            "status": "completed",
            "content": [
                {"type": "output_text", "text": "Local done.", "annotations": []}
            ],
        }

    async def responses(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.requests.append(body)
        if (hook := self.options.get("request_hook")) is not None:
            await hook(body)
        auxiliary = body.get("model") != "~test/model"
        if not auxiliary:
            self.calls += 1
        calls_tool = (
            not auxiliary
            and self.calls % 2
            and self.options.get("tool", "mcp_test_write")
        )
        item = self._tool_call() if calls_tool else self._answer()
        return responses_stream(f"response_{self.calls}", item)

    async def models(self, _request: web.Request) -> web.Response:
        if "code" in self.options or self.options.get("code_mode_only"):
            # Match models such as GPT-6.1-Sol that require code mode even when
            # the optional feature is disabled in the managed configuration.
            return web.json_response({"models": [CODE_MODE_MODEL]})
        return web.json_response({"data": []})

    async def serve(self) -> tuple[web.AppRunner, int]:
        """Start the endpoint on a loopback port."""
        app = web.Application(client_max_size=16 * 1024 * 1024)
        app.router.add_post("/v1/responses", self.responses)
        app.router.add_get("/v1/models", self.models)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        return runner, runner.addresses[0][1]


class _FixtureRun:
    """One engine run (and its resumes) against the pinned runtime."""

    def __init__(self, accessor: LocalAccessor, port: int, options: FixtureOptions):
        self.accessor = accessor
        self.options = options
        self.store = MemoryStore(fail_save=options.get("fail_checkpoint", False))
        self.state: dict[str, Any] = {}
        self.events: list[dict[str, Any]] = []
        self.permissions: list[dict[str, Any]] = []
        self.external = ""
        self.cancel_on_native = False
        self.owner: asyncio.Task[RunResult] | None = None
        self.session = str(uuid.uuid4())
        self.auth = CodexAuthConfiguration(
            "openrouter",
            uuid.uuid4(),
            {"api_key": "local-fake-only"},
            base_url=f"http://127.0.0.1:{port}/v1",
        )

    async def binding(self, external_id: str, metadata: dict[str, Any]) -> None:
        self.external = external_id
        self.state.update(metadata)

    async def emit(self, event: dict[str, Any]) -> None:
        self.events.append(event)
        if (
            self.cancel_on_native
            and event.get("type") == "tool_started"
            and event.get("tool") == "bash"
            and self.owner is not None
        ):
            self.owner.cancel()

    async def permission(self, **kwargs: object) -> str:
        self.permissions.append(kwargs)
        return "deny"

    def engine(self, registry: ToolRegistry, *, resumed: bool = False) -> CodexEngine:
        return codex_engine(
            registry,
            self.accessor,
            session=CodexSession(
                auth=self.auth,
                session_store=self.store,
                external_session_id=self.external if resumed else "",
                engine_state=self.state if resumed else None,
            ),
            emit=self.emit,
            evaluator=self.options.get("evaluator"),
            on_binding=self.binding,
        )

    def run_options(self, history: list[LLMMessage]) -> RunOptions:
        return RunOptions(
            session_id=self.session,
            on_permission=self.permission,
            skills=list(self.options.get("skills", ())),
            history=history,
        )

    def _start(self) -> tuple[CodexEngine, asyncio.Task[RunResult]]:
        options = self.options
        engine = self.engine(options.get("registry") or extension_registry())
        run_options = self.run_options(options.get("history", []))
        run_options.steering = options.get("steering")
        run_options.message_skills = options.get("message_skills", NO_MESSAGE_SKILLS)
        self.owner = asyncio.create_task(
            engine.run(
                options.get("prompt", DEFAULT_PROMPT),
                options.get("agent", "build"),
                "openrouter/test/model",
                options.get("mode", "build"),
                run_options,
            )
        )
        return engine, self.owner

    async def first(self) -> RunResult:
        _, owner = self._start()
        return await asyncio.wait_for(owner, 35)

    async def cancelled(self) -> None:
        """Run until the first native shell call starts, then stop the run."""
        self.cancel_on_native = True
        engine, owner = self._start()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(owner, 35)
        self._assert_cancelled_checkpoint(engine)

    def resumes(self) -> Sequence[tuple[str, str]]:
        """Return the (agent, mode) of every cold resume after the first run."""
        if self.options.get("resume"):
            return [
                (self.options.get("agent", "build"), self.options.get("mode", "build"))
            ]
        return self.options.get("resume_modes", ())

    def _assert_cancelled_checkpoint(self, engine: CodexEngine) -> None:
        # The owner lease was released: every Codex process tree is gone.
        assert all(s.process.returncode is not None for s in self.accessor.streams)
        confirmed = engine.terminal.is_set() and engine.status in {
            "interrupted",
            "completed",
        }
        checkpointed = confirmed and not self.options.get("fail_checkpoint", False)
        assert self.state["codex_dirty"] is not checkpointed
        assert bool(self.store.entry) is checkpointed
        assert engine.engine_state["codex_dirty"] == self.state["codex_dirty"]
        assert not any(e["type"] == "step_finish" for e in self.events)

    async def resume(self, agent: str, mode: str) -> RunResult:
        shutil.rmtree(self.accessor.path(home_for(self.session)))
        engine = self.engine(extension_registry(), resumed=True)
        history = [
            *self.options.get("history", []),
            LLMMessage(role="user", content=self.options.get("prompt", DEFAULT_PROMPT)),
        ]
        return await asyncio.wait_for(
            engine.run(
                RESUME_PROMPT,
                agent,
                "openrouter/test/model",
                mode,
                self.run_options(history),
            ),
            35,
        )


DEFAULT_PROMPT = "Local test only."
RESUME_PROMPT = "Continue the local conversation."


@asynccontextmanager
async def _fixture(
    tmp_path: Path, options: FixtureOptions
) -> AsyncGenerator[tuple[_FakeModel, _FixtureRun]]:
    """Serve the fake model and a local workspace; stop both afterwards."""
    if not await asyncio.to_thread(PINNED.exists):
        pytest.skip("Pinned Codex binary unavailable; set OPENCURIA_TEST_CODEX_BINARY")
    model = _FakeModel(options)
    runner, port = await model.serve()
    accessor = LocalAccessor(tmp_path / "workspace")
    try:
        for path, content in options.get("fixture_files", {}).items():
            await accessor.write_file("/workspace/" + path, content)
        yield model, _FixtureRun(accessor, port, options)
    finally:
        for stream in accessor.streams:
            if stream.process.returncode is None:
                await stream.aclose()
        await runner.cleanup()


async def fixture_run(
    tmp_path: Path, **options: Unpack[FixtureOptions]
) -> FixtureResult:
    """Run the pinned Codex runtime against a local workspace and fake model."""
    async with _fixture(tmp_path, options) as (model, run):
        result = await run.first()
        for agent, mode in run.resumes():
            result = await run.resume(agent, mode)
        return (
            result,
            run.events,
            run.accessor,
            model.requests,
            run.permissions,
            run.state,
        )


async def fixture_cancelled_run(
    tmp_path: Path, **options: Unpack[FixtureOptions]
) -> tuple[list[dict[str, Any]], LocalAccessor, dict[str, Any]]:
    """Stop a fixture run once its first native shell call started.

    Returns the events, the accessor and the bound engine state.
    """
    async with _fixture(tmp_path, options) as (_model, run):
        await run.cancelled()
        return run.events, run.accessor, run.state


class QueueStream:
    """A protocol stream fed and drained through queues (JSON frames out)."""

    def __init__(self) -> None:
        self.input: asyncio.Queue[bytes] = asyncio.Queue()
        self.output: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def send(self, data: bytes) -> None:
        await self.output.put(json.loads(data))

    async def receive(self) -> bytes:
        return await self.input.get()

    async def send_eof(self) -> None:
        return None

    async def wait_closed(self) -> int | None:
        return None

    async def aclose(self) -> None:
        return None


async def drop_event(event: dict[str, Any]) -> None:
    """Ignore lifecycle events in dispatch-only tests."""


async def no_server_requests(method: str, params: dict[str, Any]) -> dict[str, Any]:
    """Deny every host-executed request (tests that expect none)."""
    raise RuntimeError(f"Unexpected Codex server request {method}")


def auth(provider="chatgpt", connection=None):
    return CodexAuthConfiguration(
        provider,
        connection or uuid.uuid4(),
        {
            "access": "fake-private-access",
            "account_id": "fake-account",
            "api_key": "local-fake-only",
        },
    )


def snapshot(session: object) -> dict[str, Any]:
    data = b'{"type":"session_meta"}\n'
    return {
        "version": 1,
        "home": home_for(str(session)),
        "files": [
            {
                "path": "sessions/2026/10/20/rollout-example.jsonl",
                "data": base64.b64encode(data).decode(),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        ],
    }


def create_codex_session(data, **kwargs):
    return data.service.create_session(
        NewSession(
            workspace_id=data.workspace.id,
            organization_id=data.org,
            user_id=data.owner.id,
            prompt="Review this repository",
            harness_id="codex",
            **kwargs,
        ),
    )
