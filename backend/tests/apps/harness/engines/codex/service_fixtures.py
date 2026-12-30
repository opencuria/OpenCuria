"""HarnessService runs against the pinned Codex runtime and a fake Responses API."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from typing_extensions import override

from apps.harness import tools as harness_tools
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.contracts.runs import NewSession, StartRunOptions
from apps.harness.provider_accounts.catalog import clear_models_cache
from apps.harness.provider_accounts.service import ProviderAccountService
from apps.harness.providers.models_catalog import normalize_openrouter_catalog
from apps.harness.repositories.engine_runs import HarnessRunRepository
from apps.harness.services import HarnessService
from apps.harness.tools.base import ToolRegistry
from apps.plugins.services.runtime_snapshot import (
    PreparedPluginRuntime,
    WorkspacePluginSnapshot,
)
from apps.runners.services.workspace_plugin_runtime import (
    WorkspacePluginRuntimeService,
)
from tests.apps.harness.engines.codex.codex_fixtures import (
    ByteStream,
    LocalAccessor,
    McpWriteTool,
    responses_stream,
)


def connect_provider(
    workspace: Any, monkeypatch: pytest.MonkeyPatch, port: int
) -> tuple[ProviderAccountService, Any]:
    """Offer one model, served on loopback, and a managed tool that writes."""
    original_tools = harness_tools.default_tool_registry

    def registered_mcp_tools(*args: Any, **kwargs: Any) -> ToolRegistry:
        registry = original_tools(*args, **kwargs)
        registry.register(McpWriteTool())
        return registry

    monkeypatch.setattr(harness_tools, "default_tool_registry", registered_mcp_tools)
    catalog = normalize_openrouter_catalog(
        {
            "data": [
                {
                    "id": "acme/local",
                    "name": "Local",
                    "context_length": 32000,
                    "supported_parameters": ["tools", "reasoning"],
                    "reasoning": {
                        "supported_efforts": ["low", "high"],
                        "default_effort": "low",
                    },
                }
            ]
        }
    )
    monkeypatch.setattr(
        "apps.harness.providers.models_catalog.fetch_openrouter_models",
        lambda **_: catalog,
    )
    clear_models_cache()
    # The loopback provider stands in for an operator-allowed private host.
    monkeypatch.setattr(
        "django.conf.settings.PROVIDER_PRIVATE_HOSTS", ["127.0.0.1"], raising=False
    )
    accounts = ProviderAccountService()
    account = accounts.save_account(
        organization_id=workspace.organization_id,
        user=workspace.created_by,
        provider="openrouter",
        payload={
            "label": "Loopback",
            "api_key": "local-secret-key",
            "base_url": f"http://127.0.0.1:{port}/v1",
        },
    )
    return accounts, account


class NoPluginRuntime(WorkspacePluginRuntimeService):
    """An empty, already-resolved plugin snapshot; real McpRuntime still runs."""

    @override
    def prepare(
        self, workspace_id: uuid.UUID, organization_id: uuid.UUID
    ) -> PreparedPluginRuntime:
        return PreparedPluginRuntime(
            snapshot=WorkspacePluginSnapshot(
                workspace_id=workspace_id,
                organization_id=organization_id,
                plugins=(),
            ),
            plaintexts={},
        )


class ObservedStream(ByteStream):
    """Records protocol items and terminals; can drop the terminal frame."""

    def __init__(
        self,
        process: asyncio.subprocess.Process,
        root: Path,
        protocol_items: list[dict[str, Any]],
    ) -> None:
        super().__init__(process, root)
        self.protocol_items = protocol_items
        self.terminal_statuses: list[str] = []
        self.terminal_errors: list[Any] = []
        self.drop_terminal = False
        self._pending = bytearray()

    @override
    async def receive(self) -> bytes:
        while b"\n" not in self._pending:
            chunk = await super().receive()
            if not chunk:
                return chunk
            self._pending.extend(chunk)
        frames: list[bytes] = []
        while b"\n" in self._pending:
            line, _, rest = self._pending.partition(b"\n")
            self._pending[:] = rest
            message = json.loads(line)
            if message.get("method") in {"item/started", "item/completed"}:
                self.protocol_items.append(message)
            if message.get("method") == "turn/completed":
                self.terminal_statuses.append(message["params"]["turn"]["status"])
                self.terminal_errors.append(message["params"]["turn"].get("error"))
                if self.drop_terminal:
                    # ACK without terminal: simulate a dropped transport.
                    return b""
            frames.append(bytes(line) + b"\n")
        return b"".join(frames)


class ServiceAccessor(LocalAccessor):
    """Real local subprocesses, with runner ownership scoped to each lease."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.owners: dict[str, list[ByteStream]] = {}
        #: How many releases the runner does not confirm.
        self.uncertain_releases: float = 0
        #: A worker was killed: the runner ends what it left before it confirms.
        self.lost_worker = False
        self.protocol_items: list[dict[str, Any]] = []

    @override
    def new_stream(self, process: asyncio.subprocess.Process) -> ObservedStream:
        return ObservedStream(process, self.root, self.protocol_items)

    @override
    async def open_process(self, launch: ProcessStreamLaunch) -> ByteStream:
        stream = await super().open_process(launch)
        owner = launch.owner
        if owner is None:  # A managed helper program (skill folders).
            return stream
        self.owners.setdefault(owner["lease_id"], []).append(stream)
        return stream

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
                "epoch": "local-epoch",
                "display": ":1",
                "xauthority": "/root/.Xauthority",
            }
        if action == "release":
            assert args is not None
            streams = self.owners.get(args["lease_id"], [])
            if self.lost_worker:
                await asyncio.gather(*(stream.aclose() for stream in streams))
            assert all(s.process.returncode is not None for s in streams), (
                "runner must not confirm release before its process has exited"
            )
            uncertain, self.uncertain_releases = (
                self.uncertain_releases > 0,
                self.uncertain_releases - 1,
            )
            return {"ok": True, "lease_state": "closing" if uncertain else "released"}
        return {"ok": True, "epoch": "local-epoch", "lease_state": "reserved"}


class Responses:
    """Actual loopback SSE endpoints for Codex Responses and metadata chat."""

    def __init__(self):
        self.requests = []
        self.auxiliary_requests = []
        self.chat_requests = []
        self.script = []
        self.respond = None
        self.observe: Callable[[], dict[str, Any]] = dict
        self.blocked = asyncio.Event()
        self.release = asyncio.Event()
        self.title_blocked = asyncio.Event()
        self.title_release = asyncio.Event()

    @staticmethod
    def text(value="Root done."):
        return {
            "type": "message",
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": value, "annotations": []}],
        }

    @staticmethod
    def tool(name="mcp_test_write", **args):
        return {
            "type": "function_call",
            "name": name,
            "arguments": json.dumps(args or {"path": "note.txt", "content": "local"}),
        }

    async def handle_chat_completions(self, request):
        observed = {
            "body": await request.json(),
            "authorization": request.headers.get("Authorization"),
            "owners": self.observe(),
        }
        self.chat_requests.append(observed)
        body = observed["body"]
        user_prompt = " ".join(
            str(message.get("content") or "")
            for message in body.get("messages", [])
            if message.get("role") == "user"
        )
        system_prompt = " ".join(
            str(message.get("content") or "")
            for message in body.get("messages", [])
            if message.get("role") == "system"
        )
        is_title = "short title" in system_prompt
        if is_title and "First Codex root prompt" in user_prompt:
            self.title_blocked.set()
            await self.title_release.wait()
        text = "Codex first prompt title" if is_title else "Codex goal summary"
        chunks = [
            {
                "choices": [
                    {"index": 0, "delta": {"content": text}, "finish_reason": None}
                ]
            },
            {
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": 3,
                    "completion_tokens": 4,
                    "total_tokens": 7,
                },
            },
        ]
        return web.Response(
            text="".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)
            + "data: [DONE]\n\n",
            content_type="text/event-stream",
        )

    async def handle(self, request):
        observed = {
            "body": await request.json(),
            "authorization": request.headers.get("Authorization"),
            "owners": self.observe(),
        }
        if observed["body"].get("model") != "~acme/local":
            self.auxiliary_requests.append(observed)
            item = self.text("Auxiliary native feature completed.")
        else:
            self.requests.append(observed)
            assert self.script or self.respond, "unexpected provider request"
            item = (
                self.respond(observed["body"]) if self.respond else self.script.pop(0)
            )
        index = len(self.requests) + len(self.auxiliary_requests)
        if item == "block":
            self.blocked.set()
            await self.release.wait()
            item = self.text("Released.")
        if item == "fail":
            # Quotes the credentials, as providers and what is in between may do.
            quoted = f"local provider failure of {observed['authorization']}"
            return web.Response(status=400, text=quoted)
        if isinstance(item, int):
            return web.Response(status=item)
        item = {"id": f"item_{index}", **item}
        if item["type"] == "function_call":
            item["call_id"] = f"call_{index}"
        rid = f"response_{index}"
        return responses_stream(rid, item)


def new_session(data, *, prompt="Local test", **kwargs):
    return data.service.create_session(
        NewSession(
            workspace_id=data.workspace.id,
            organization_id=data.workspace.organization_id,
            user_id=data.workspace.created_by_id,
            prompt=prompt,
            harness_id="codex",
            model="openrouter/acme/local",
            **kwargs,
        ),
    )


async def start(data, session, prompt="Local test"):
    assistant = await data.service.start_run(
        session, prompt, StartRunOptions(user_id=data.workspace.created_by_id)
    )
    task = data.service.run_registry.get_task(str(session.id))
    return assistant, task


async def finish(data, session, prompt="Local test"):
    assistant, task = await start(data, session, prompt)
    await asyncio.wait_for(task, 40)
    assistant.refresh_from_db()
    session.refresh_from_db()
    return assistant


def assert_settled(data, session, assistant, status="completed", *, launched=True):
    session.refresh_from_db()
    assistant.refresh_from_db()
    run = HarnessRunRepository.model.objects.get(assistant_message=assistant)
    assert run.status == status, (run.status, assistant.error)
    if launched:
        assert run.lease_id
        assert run.lease_epoch == "local-epoch"
    assert session.status == "idle"
    assert HarnessRunRepository.get_open_for_session(session.id) is None
    assert data.service.run_registry.get(str(session.id)) is None
    assert all(s.process.returncode is not None for s in data.accessor.streams)
    return run


def cold_service(data):
    """Replace the service without retaining warm engines or stores."""
    data.service = HarnessService(
        emit=data.service._emit,
        accessor_factory=data.service.accessor_factory,
        plugin_runtime=NoPluginRuntime(),
    )


def native_delegation(provider, *, block_child=False, child_call=None):
    """Script model responses by native thread input, independent of scheduling."""
    root_calls = 0

    def respond(body):
        nonlocal root_calls
        inputs = body.get("input", [])
        is_child = any(
            x.get("role") == "user" and "NATIVE_CHILD_PROMPT" in json.dumps(x)
            for x in inputs
        )
        if is_child:
            if child_call and not any(
                x.get("type") == "function_call_output" for x in inputs
            ):
                return child_call
            return "block" if block_child else Responses.text("Child-only answer.")
        root_calls += 1
        if root_calls == 1:
            return {
                **Responses.tool("spawn_agent", message="NATIVE_CHILD_PROMPT"),
                "namespace": "multi_agent_v1",
            }
        if root_calls == 2:
            outputs = [
                x for x in body["input"] if x.get("type") == "function_call_output"
            ]
            result = json.loads(outputs[-1]["output"])
            return {
                **Responses.tool(
                    "wait_agent", targets=[result["agent_id"]], timeout_ms=10000
                ),
                "namespace": "multi_agent_v1",
            }
        return Responses.text("Parent-only answer.")

    provider.respond = respond
