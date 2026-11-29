"""HarnessService runs against the pinned Codex runtime and a fake Responses API."""

from __future__ import annotations

import asyncio
import json

from aiohttp import web

from apps.harness.engines.run_repository import HarnessRunRepository
from apps.harness.harness_service import HarnessService
from apps.harness.tests.engines.codex.support import LocalAccessor
from apps.plugins.runtime_snapshot import (
    PreparedPluginRuntime,
    WorkspacePluginSnapshot,
)


class ServiceAccessor(LocalAccessor):
    """Real local subprocesses, with runner ownership scoped to each lease."""

    def __init__(self, root):
        super().__init__(root)
        self.owners = {}
        self.uncertain_release = False
        self.protocol_items = []

    async def open_process(self, argv, cwd, env, **kwargs):
        stream = await super().open_process(argv, cwd, env, **kwargs)
        self.owners.setdefault(kwargs["owner"]["lease_id"], []).append(stream)
        receive = stream.receive
        stream.terminal_statuses = []
        stream.drop_terminal = False
        pending = bytearray()

        async def observed_receive():
            while b"\n" not in pending:
                chunk = await receive()
                if not chunk:
                    return chunk
                pending.extend(chunk)
            frames = []
            while b"\n" in pending:
                line, _, rest = pending.partition(b"\n")
                pending[:] = rest
                message = json.loads(line)
                if message.get("method") in {"item/started", "item/completed"}:
                    self.protocol_items.append(message)
                if message.get("method") == "turn/completed":
                    stream.terminal_statuses.append(message["params"]["turn"]["status"])
                    if stream.drop_terminal:
                        # ACK without terminal: simulate a dropped transport.
                        return b""
                frames.append(line + b"\n")
            return b"".join(frames)

        stream.receive = observed_receive
        return stream

    async def desktop_action(self, action, args):
        self.actions.append(action)
        if action == "binding":
            return {
                "ok": True,
                "epoch": "local-epoch",
                "display": ":1",
                "xauthority": "/root/.Xauthority",
                "protocol_version": 2,
            }
        if action == "release":
            assert all(
                s.process.returncode is not None
                for s in self.owners.get(args["lease_id"], [])
            ), "runner must not confirm release before its process has exited"
            return {
                "ok": True,
                "lease_state": "closing" if self.uncertain_release else "released",
            }
        return {"ok": True, "epoch": "local-epoch", "lease_state": "reserved"}


class Responses:
    """Actual loopback SSE endpoints for Codex Responses and metadata chat."""

    def __init__(self):
        self.requests = []
        self.auxiliary_requests = []
        self.chat_requests = []
        self.script = []
        self.respond = None
        self.observe = lambda: {}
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
            return web.Response(status=400, text="local provider failure")
        item = {"id": f"item_{index}", **item}
        if item["type"] == "function_call":
            item["call_id"] = f"call_{index}"
        rid = f"response_{index}"
        events = [
            {
                "type": "response.created",
                "response": {"id": rid, "status": "in_progress", "output": []},
            },
            {"type": "response.output_item.added", "output_index": 0, "item": item},
            {"type": "response.output_item.done", "output_index": 0, "item": item},
            {
                "type": "response.completed",
                "response": {
                    "id": rid,
                    "status": "completed",
                    "output": [item],
                    "usage": {
                        "input_tokens": 10,
                        "output_tokens": 5,
                        "total_tokens": 15,
                    },
                },
            },
        ]
        return web.Response(
            text="".join(
                "event: " + e["type"] + "\ndata: " + json.dumps(e) + "\n\n"
                for e in events
            ),
            content_type="text/event-stream",
        )


def new_session(data, *, prompt="Local test", **kwargs):
    return data.service.create_session(
        workspace_id=data.workspace.id,
        organization_id=data.workspace.runner.organization_id,
        user_id=data.workspace.created_by_id,
        prompt=prompt,
        harness_id="codex",
        model="openrouter/acme/local",
        **kwargs,
    )


async def start(data, session, prompt="Local test"):
    assistant = await data.service.start_run(
        session, prompt, user_id=data.workspace.created_by_id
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
        emit=data.service._emit, accessor_factory=data.service._accessor_factory
    )
    data.service.plugin_runtime.prepare = lambda *_: PreparedPluginRuntime(
        snapshot=WorkspacePluginSnapshot(
            workspace_id=data.workspace.id,
            organization_id=data.workspace.runner.organization_id,
            plugins=(),
        ),
        plaintexts={},
    )


def native_delegation(provider, *, block_child=False, child_tool=False):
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
            if child_tool and not any(
                x.get("type") == "function_call_output" for x in inputs
            ):
                return Responses.tool(
                    "exec_command",
                    cmd="printf native-child > child-native.txt",
                    yield_time_ms=1000,
                )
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
