"""Pinned Codex runtime fixtures: local accessor, fake Responses endpoint, streams."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import shutil
import signal
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web

from apps.harness.access.base import WorkspaceAccessor
from apps.harness.access.file_types import FileContent
from apps.harness.contracts.engine import RunOptions
from apps.harness.contracts.steering import SteeringChannel
from apps.harness.engines.codex.auth import CodexAuthConfiguration
from apps.harness.engines.codex.engine import CodexEngine, CodexSession
from apps.harness.engines.codex.session_store import (
    home_for,
    validate_snapshot,
)
from apps.harness.engines.shared.observers import (
    BindingCallback,
    ChildEventCallback,
    EmitCallback,
    EngineObservers,
)
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.providers.base import LLMMessage
from apps.harness.tests.fakes import FakeAccessor
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import ToolRegistry
from apps.harness.tools.files import WriteTool

PINNED = Path(
    os.environ.get(
        "OPENCURIA_TEST_CODEX_BINARY",
        Path(__file__).resolve().parents[6]
        / ".opencuria/codex-test-runtime/package/bin/codex-app-server",
    )
)


def responses_stream(response_id: str, item: dict[str, Any]) -> web.Response:
    """Answer one Responses API call with *item* as its only streamed output."""
    events = [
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


class ByteStream:
    def __init__(self, process):
        self.process = process
        self.root = Path("/workspace")
        self.stderr = asyncio.create_task(process.stderr.read())

    async def send(self, data):
        data = data.replace(
            b'"cwd":"/workspace"', b'"cwd":' + json.dumps(str(self.root)).encode()
        )
        self.process.stdin.write(data)
        await self.process.stdin.drain()

    async def receive(self):
        return await self.process.stdout.read(65536)

    async def send_eof(self):
        self.process.stdin.close()

    async def wait_closed(self):
        return await self.process.wait()

    async def aclose(self):
        self.process.stdin.close()
        try:
            await asyncio.wait_for(self.process.wait(), 5)
        except TimeoutError:
            os.killpg(self.process.pid, signal.SIGKILL)
            await self.process.wait()
        await self.stderr


class LocalAccessor:
    def __init__(self, root):
        self.root = root
        self.streams = []
        self.opened = []
        self.actions = []
        self.root.mkdir(parents=True)

    def path(self, path):
        return (
            self.root / path.removeprefix("/workspace/")
            if path.startswith("/workspace/")
            else self.root
            if path == "/workspace"
            else Path(path)
        )

    async def read_file(self, path, max_size=None):
        from apps.harness.access.base import RunnerAccessorError

        try:
            data = self.path(path).read_bytes()
        except FileNotFoundError:
            raise RunnerAccessorError("File not found") from None
        return FileContent(
            content=data[:max_size],
            size=len(data),
            truncated=max_size is not None and len(data) > max_size,
        )

    read_file_no_follow = read_file

    async def write_file(self, path, content, mode=0o644):
        p = self.path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
        p.chmod(mode)

    async def exec_wait(self, command, workdir="/workspace", env=None, timeout=None):
        # Local fixture emulates guest absolute path, preserving it in snapshots.
        argv = [x.replace("/workspace", str(self.root)) for x in command]
        if command[0] == "python3" and "restore" in command:
            target = self.path(command[-1]).parent / "restore.json"
            data = json.loads(target.read_bytes())
            data["home"] = str(self.path(command[-1]))
            target.write_text(json.dumps(data))
        process = await asyncio.create_subprocess_exec(
            *argv,
            cwd=self.root,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await process.communicate()
        assert process.returncode == 0, err.decode()
        out = out.replace(str(self.root).encode(), b"/workspace")
        if command[0] == "python3" and "snapshot" in command:
            import hashlib

            parent = self.path(command[-1]).parent
            chunks = sorted(
                parent.glob("snapshot-*.part"),
                key=lambda path: int(path.stem.split("-")[-1]),
            )
            data = b"".join(p.read_bytes() for p in chunks)
            record = json.loads(data)
            record["home"] = command[-1]
            data = json.dumps(record, separators=(",", ":")).encode()
            for p in chunks:
                p.unlink()
            for index, offset in enumerate(range(0, len(data), 4 * 1024 * 1024)):
                (parent / f"snapshot-{index}.part").write_bytes(
                    data[offset : offset + 4 * 1024 * 1024]
                )
            out = (
                hashlib.sha256(data).hexdigest()
                + ":"
                + str((len(data) + 4 * 1024 * 1024 - 1) // (4 * 1024 * 1024))
            ).encode()
        return SimpleNamespace(
            exit_code=process.returncode, stdout=out.decode(), stderr=err.decode()
        )

    async def ensure_runtime_artifact(self, name, version):
        assert (name, version) == ("codex-agent", "0.166.0")
        return str(PINNED)

    async def open_process(self, argv, cwd, env, **kwargs):
        assert set(env) <= {
            "CODEX_HOME",
            "OPENCURIA_CODEX_API_KEY",
            "DISPLAY",
            "XAUTHORITY",
        }
        assert kwargs["owner"]["lease_id"]
        self.opened.append(argv)
        home = self.path(env.get("CODEX_HOME", "/workspace/home/.codex"))
        process = await asyncio.create_subprocess_exec(
            *argv,
            cwd=self.path(cwd),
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
        stream = ByteStream(process)
        stream.root = self.root
        self.streams.append(stream)
        return stream

    async def desktop_action(self, action, args):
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
    def __init__(self, *, fail_save=False):
        self.entry = None
        self.fail_save = fail_save

    async def save(self, external_id, generation, snapshot):
        if self.fail_save:
            raise RuntimeError("Checkpoint storage unavailable")
        self.entry = {
            "uuid": generation,
            "generation": generation,
            "snapshot": snapshot,
        }

    async def load(self, external_id, home):
        validate_snapshot(self.entry["snapshot"], home)
        return self.entry


async def fixture_run(
    tmp_path,
    *,
    mode="build",
    agent="build",
    tool="mcp_test_write",
    args=None,
    code: str | None = None,
    evaluator: PermissionEvaluator | None = None,
    resume=False,
    cancel_on_native=False,
    fail_checkpoint=False,
    resume_modes=(),
    fixture_files=None,
    skills=(),
    namespace=None,
    response_item=None,
    registry=None,
    code_mode_only=False,
    prompt: str = "Local test only.",
    history: list[LLMMessage] | None = None,
    steering: SteeringChannel | None = None,
    request_hook: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    resume_prompt: str = "Continue the local conversation.",
    execution_environment: dict[str, str] | None = None,
):
    if not PINNED.exists():
        pytest.skip("Pinned Codex binary unavailable; set OPENCURIA_TEST_CODEX_BINARY")
    requests = []
    calls = 0

    async def responses(request):
        nonlocal calls
        body = await request.json()
        requests.append(body)
        if request_hook is not None:
            await request_hook(body)
        auxiliary = body.get("model") != "~test/model"
        if not auxiliary:
            calls += 1
        if not auxiliary and calls % 2 and response_item:
            item = {"id": f"native_{calls}", **response_item}
        elif not auxiliary and calls % 2 and tool:
            item = {
                "id": f"fc_{calls}",
                "type": "function_call",
                "call_id": f"call_{calls}",
                "name": tool,
                "arguments": json.dumps(
                    args or {"path": "note.txt", "content": "codex local test"}
                ),
            }
            if namespace:
                item["namespace"] = namespace
            if code is not None:
                item.update(type="custom_tool_call", input=code)
                del item["arguments"]
        else:
            item = {
                "id": f"msg_{calls}",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [
                    {"type": "output_text", "text": "Local done.", "annotations": []}
                ],
            }
        rid = f"response_{calls}"
        return responses_stream(rid, item)

    app = web.Application(client_max_size=16 * 1024 * 1024)
    app.router.add_post("/v1/responses", responses)

    async def models(_):
        if code is not None or code_mode_only:
            # Match models such as GPT-6.1-Sol that require code mode even when
            # the optional feature is disabled in the managed configuration.
            return web.json_response(
                {
                    "models": [
                        {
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
                    ]
                }
            )
        return web.json_response({"data": []})

    app.router.add_get("/v1/models", models)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    accessor = local = LocalAccessor(tmp_path / "workspace")
    if execution_environment is not None:
        from apps.harness.access.environment import ExecutionEnvironmentAccessor

        accessor = ExecutionEnvironmentAccessor(accessor, execution_environment)
    for path, content in (fixture_files or {}).items():
        await accessor.write_file("/workspace/" + path, content)
    store = MemoryStore(fail_save=fail_checkpoint)
    state = {}
    events = []
    permissions = []
    external = ""

    async def binding(external_id, metadata):
        nonlocal external
        external = external_id
        state.update(metadata)

    owner = None

    async def emit(event):
        events.append(event)
        if (
            cancel_on_native
            and event.get("type") == "tool_started"
            and event.get("tool") == "bash"
        ):
            owner.cancel()

    async def permission(**kwargs):
        permissions.append(kwargs)
        return "deny"

    session = str(uuid.uuid4())
    auth = CodexAuthConfiguration(
        "openrouter",
        uuid.uuid4(),
        {"api_key": "local-fake-only"},
        base_url=f"http://127.0.0.1:{port}/v1",
    )
    try:
        engine = codex_engine(
            registry or extension_registry(),
            accessor,
            session=CodexSession(auth=auth, session_store=store),
            emit=emit,
            evaluator=evaluator,
            on_binding=binding,
        )
        owner = asyncio.create_task(
            engine.run(
                prompt,
                agent,
                "openrouter/test/model",
                mode,
                RunOptions(
                    session_id=session,
                    on_permission=permission,
                    skills=list(skills),
                    history=history or [],
                    steering=steering,
                ),
            )
        )
        if cancel_on_native:
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(owner, 35)
            # The owner lease was released: every Codex process tree is gone.
            assert all(s.process.returncode is not None for s in local.streams)
            confirmed = engine.terminal.is_set() and engine.status in {
                "interrupted",
                "completed",
            }
            assert state["codex_dirty"] is not (confirmed and not fail_checkpoint)
            assert (store.entry is not None) is (confirmed and not fail_checkpoint)
            assert engine.engine_state["codex_dirty"] == state["codex_dirty"]
            assert not any(e["type"] == "step_finish" for e in events)
            return None, events, accessor, requests, permissions, state
        result = await asyncio.wait_for(owner, 35)
        for next_agent, next_mode in [(agent, mode)] if resume else resume_modes:
            shutil.rmtree(accessor.path(home_for(session)))
            engine = codex_engine(
                extension_registry(),
                accessor,
                session=CodexSession(
                    auth=auth,
                    session_store=store,
                    external_session_id=external,
                    engine_state=state,
                ),
                emit=emit,
                evaluator=evaluator,
                on_binding=binding,
            )
            result = await asyncio.wait_for(
                engine.run(
                    resume_prompt,
                    next_agent,
                    "openrouter/test/model",
                    next_mode,
                    RunOptions(
                        session_id=session,
                        on_permission=permission,
                        skills=list(skills),
                        history=[
                            *(history or []),
                            LLMMessage(role="user", content=prompt),
                        ],
                    ),
                ),
                35,
            )
        return result, events, accessor, requests, permissions, state
    finally:
        for stream in accessor.streams:
            if stream.process.returncode is None:
                await stream.aclose()
        await runner.cleanup()


class QueueStream:
    def __init__(self):
        self.input = asyncio.Queue()
        self.output = asyncio.Queue()

    async def send(self, data):
        await self.output.put(json.loads(data))

    async def receive(self):
        return await self.input.get()

    async def aclose(self):
        pass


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


def snapshot(session):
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
        workspace_id=data.workspace.id,
        organization_id=data.org,
        user_id=data.owner.id,
        prompt="Review this repository",
        harness_id="codex",
        **kwargs,
    )
