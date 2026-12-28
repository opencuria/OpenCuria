"""Turns of the pinned Codex runtime that move between two workers.

Each run gets an engine and an app-server of its own, like in two workers; the
workspace and the engine state of the chat are the same.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypedDict, Unpack

from aiohttp import web

from apps.harness.contracts.engine import RunOptions, RunResult
from apps.harness.contracts.handover import HANDOVER_FINISH, PauseGate, PauseLevel
from apps.harness.contracts.steering import SteeringChannel
from apps.harness.engines.codex.auth import CodexAuthConfiguration
from apps.harness.engines.codex.continuation import NOTE_NAME
from apps.harness.engines.codex.engine import CodexEngine
from apps.harness.engines.codex.hold import TurnHold
from apps.harness.engines.codex.protocol import CodexRPCError
from apps.harness.engines.codex.turn import CodexSession
from apps.harness.engines.shared.session import SessionBinding, read_binding
from apps.harness.json_types import JsonObject
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.providers.base import LLMMessage
from apps.harness.tools.base import ToolRegistry
from tests.apps.harness.engines.codex.codex_fixtures import (
    CODE_MODE_MODEL,
    LocalAccessor,
    codex_engine,
    extension_registry,
)
from tests.apps.harness.support.helpers import poll_until

Call = tuple[str, dict[str, Any]]

#: What a call of the note looks like that was put off.
_PUT_OFF = re.compile(r"^- (\S+)\n  (\{.*\})$", re.MULTILINE)


#: Lets a command take until Codex may begin nothing new, at most five seconds.
UNTIL_HELD = (
    "n=0; until grep -qs trusted_hash .opencuria/harness/codex/*/*/config.toml"
    " || [ $n -gt 50 ]; do n=$((n+1)); sleep 0.1; done; sleep 0.3; "
)


def bash(name: str, more: str = "") -> Call:
    """Return a call whose one effect is a line in the workspace's effects file."""
    return "exec_command", {"cmd": f"{more}echo {name} >> effects"}


def script(code: str) -> Call:
    """Return a script of a model that works in code mode."""
    return "exec", {"code": code}


def question(text: str) -> Call:
    """Return a question to the user."""
    options = [{"label": "yes"}, {"label": "no"}]
    return "question", {"questions": [{"question": text, "options": options}]}


def write(name: str) -> Call:
    """Return an edit of a managed tool; it waits for the user in plan mode."""
    return "mcp_test_write", {"path": f"/workspace/{name}", "content": name}


def message_item(text: str, key: str) -> dict[str, Any]:
    """Return an answer of the model."""
    return {
        "id": key,
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }


def _begins_with(prompt: str, item: dict[str, Any]) -> bool:
    return item.get("role") == "user" and any(
        part.get("text", "").startswith(prompt) for part in item["content"]
    )


def notes(body: dict[str, Any]) -> list[tuple[int, str]]:
    """Return the notes of earlier workers in a request and where they stand."""
    return [
        (index, part["text"])
        for index, item in enumerate(body["input"])
        if item.get("type") == "message" and item.get("role") != "assistant"
        for part in item["content"]
        if part.get("text", "").startswith(f"<{NOTE_NAME}>")
    ]


def unanswered_notes(body: dict[str, Any]) -> list[str]:
    """Return all notes in a request, or none if the model answered the last one."""
    found = notes(body)
    if not found or any(
        item.get("type", "").endswith("_call") for item in body["input"][found[-1][0] :]
    ):
        return []
    return [note for _index, note in found]


@dataclass
class ScriptedModel:
    """Makes the calls of its rounds in turn and answers after the last one.

    It heeds what a note tells it: calls that were put off and calls of its last
    round that nothing says were carried out are made again, under new ids.
    """

    rounds: list[Sequence[Call | str]]
    asks_again: bool = True
    #: Runs before the answer to each request of the model.
    before: Callable[[dict[str, Any], int], Awaitable[None]] | None = None
    #: The calls of each response, by id.
    sent: list[dict[str, Call]] = field(default_factory=list[dict[str, Call]])
    requests: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    name: str = "call"
    #: Tools the model calls in a namespace.
    namespaces: dict[str, str] = field(default_factory=dict[str, str])
    #: Who answers a subagent, by what its first message begins with.
    children: dict[str, ScriptedModel] = field(
        default_factory=dict[str, "ScriptedModel"]
    )
    #: What the model says a request took.
    tokens: int = 10

    async def respond(self, body: dict[str, Any]) -> list[dict[str, Any]]:
        """Return the items of the next response."""
        for prompt, child in self.children.items():
            if any(_begins_with(prompt, item) for item in body["input"]):
                return await child.respond(body)
        self.requests.append(body)
        number = len(self.requests)
        if self.before is not None:
            await self.before(body, number)
        parts = self._again(body) if self.asks_again else []
        if not parts:
            parts = self.rounds.pop(0) if self.rounds else ["Done."]
        made = {
            f"{self.name}_{number}_{index}": part
            for index, part in enumerate(parts)
            if not isinstance(part, str)
        }
        self.sent.append(made)
        return [
            message_item(part, f"msg_{self.name}_{number}_{index}")
            if isinstance(part, str)
            else self._call_item(f"{self.name}_{number}_{index}", part)
            for index, part in enumerate(parts)
        ]

    def _call_item(self, key: str, call: Call) -> dict[str, Any]:
        name, arguments = call
        item = {"id": f"fc_{key}", "call_id": key, "name": name}
        if name == "exec":
            return {**item, "type": "custom_tool_call", "input": arguments["code"]}
        if name in self.namespaces:
            item["namespace"] = self.namespaces[name]
        return {**item, "type": "function_call", "arguments": json.dumps(arguments)}

    def _again(self, body: dict[str, Any]) -> list[Call | str]:
        """Return what the last note asks for, if nothing came after it."""
        if not (unanswered := unanswered_notes(body)):
            return []
        note = unanswered[-1]
        aborted = {
            item["call_id"]
            for item in body["input"]
            if item.get("type", "").endswith("_output")
            and "aborted" in json.dumps(item["output"])
        }
        put_off = [
            (name, json.loads(arguments)) for name, arguments in _PUT_OFF.findall(note)
        ]
        lost = [
            call
            for made in self.sent
            for key, call in made.items()
            if key in aborted
            and call not in put_off
            and call[1].get("cmd", "?") not in note
        ]
        return [*put_off, *lost]


def _stream(items: list[dict[str, Any]], number: int, tokens: int) -> str:
    response = {"id": f"response_{number}", "status": "completed", "output": items}
    usage = {
        "input_tokens": tokens,
        "output_tokens": 5,
        "total_tokens": tokens + 5,
    }
    events: list[dict[str, Any]] = [
        {"type": "response.created", "response": {**response, "output": []}}
    ]
    for index, item in enumerate(items):
        where = {"output_index": index, "item": item}
        events += [
            {"type": "response.output_item.added", **where},
            {"type": "response.output_item.done", **where},
        ]
    events.append(
        {"type": "response.completed", "response": {**response, "usage": usage}}
    )
    return "".join(
        f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events
    )


class ModelServer:
    """Serves a model on loopback, as the endpoint of a provider."""

    def __init__(self, model: ScriptedModel, *, code_mode: bool = False) -> None:
        """Answer for *model*; one in *code_mode* makes its calls in scripts."""
        self.model, self.code_mode = model, code_mode
        self.port = 0
        self._runner: web.AppRunner | None = None

    async def __aenter__(self) -> ModelServer:
        app = web.Application(client_max_size=1 << 26)
        app.router.add_post("/v1/responses", self._respond)
        app.router.add_get("/v1/models", self._models)
        self._runner = web.AppRunner(app, handler_cancellation=True)
        await self._runner.setup()
        await web.TCPSite(self._runner, "127.0.0.1", 0).start()
        self.port = self._runner.addresses[0][1]
        return self

    async def __aexit__(self, *_exc: object) -> None:
        assert self._runner is not None
        await self._runner.cleanup()

    async def _respond(self, request: web.Request) -> web.Response:
        body = await request.json()
        if not body["model"].startswith("~"):  # Codex takes notes of its own.
            items = [message_item("Nothing.", "aside")]
        else:
            items = await self.model.respond(body)
        return web.Response(
            text=_stream(items, len(self.model.requests), self.model.tokens),
            content_type="text/event-stream",
        )

    async def _models(self, _request: web.Request) -> web.Response:
        if self.code_mode:
            return web.json_response({"models": [CODE_MODE_MODEL]})
        return web.json_response({"data": []})


class WorkOptions(TypedDict, total=False):
    """What one worker is given; what is left out goes on as the last one left it."""

    #: Begins a new turn instead of going on with the last one.
    prompt: str
    #: What the chat holds before the prompt.
    history: list[LLMMessage]
    pause: PauseGate
    resume: JsonObject
    mode: str
    steering: SteeringChannel
    #: Runs while the user is asked; the answer comes after it.
    asked: Callable[[], Awaitable[None]]
    answer: str
    evaluator: PermissionEvaluator
    registry: ToolRegistry


@dataclass
class Work:
    """What one worker did for the turn."""

    result: RunResult
    engine: CodexEngine
    events: list[dict[str, Any]]
    permissions: list[dict[str, Any]]
    questions: list[dict[str, Any]]


class MovingTurn:
    """One session of the pinned runtime and the workers that go on with it."""

    def __init__(self, root: Path, model: ScriptedModel, *, code_mode: bool = False):
        """Keep the workspace below *root*; use the turn as a context."""
        self._server = ModelServer(model, code_mode=code_mode)
        self.accessor = LocalAccessor(root / "workspace")
        self.session = str(uuid.uuid4())
        #: The engine state of the chat.
        self.state: dict[str, Any] = {}
        #: The sessions the chat was bound to, in order.
        self.bindings: list[SessionBinding] = []
        self.works: list[Work] = []
        self.events: list[dict[str, Any]] = []

    async def __aenter__(self) -> MovingTurn:
        await self._server.__aenter__()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        for stream in self.accessor.streams:
            if stream.process.returncode is None:
                await stream.aclose()
        await self._server.__aexit__()

    async def _bind(self, state: dict[str, Any]) -> None:
        self.state = state
        self.bindings.append(self.binding)

    @property
    def binding(self) -> SessionBinding:
        """Return the thread the chat goes on with."""
        return read_binding(self.state, "")

    async def work(self, **options: Unpack[WorkOptions]) -> Work:
        """Begin a turn, or go on with it where the last worker left it."""
        events: list[dict[str, Any]] = []
        permissions: list[dict[str, Any]] = []
        questions: list[dict[str, Any]] = []

        async def emit(event: dict[str, Any]) -> None:
            events.append(event)
            self.events.append(event)

        async def permission(**asked: Any) -> str:
            permissions.append(asked)
            await options.get("asked", _at_once)()
            return options.get("answer", "once")

        async def answer(**asked: Any) -> list[str]:
            questions.append(asked)
            await options.get("asked", _at_once)()
            return [options.get("answer", "yes")]

        engine = codex_engine(
            options.get("registry") or extension_registry(),
            self.accessor,
            session=CodexSession(
                auth=CodexAuthConfiguration(
                    "openrouter",
                    uuid.uuid4(),
                    {"api_key": "local-fake-only"},
                    base_url=f"http://127.0.0.1:{self._server.port}/v1",
                ),
                binding=self.binding,
                engine_state=self.state,
            ),
            emit=emit,
            evaluator=options.get("evaluator"),
            on_binding=self._bind,
        )
        resume = options.get("resume")
        if resume is None and "prompt" not in options and self.works:
            resume = json.loads(json.dumps(self.works[-1].result.handover))
        run = RunOptions(
            session_id=self.session,
            history=options.get("history", []),
            on_permission=permission,
            on_question=answer,
            steering=options.get("steering"),
            resume=resume,
        )
        if (gate := options.get("pause")) is not None:
            run.pause = gate
        result = await asyncio.wait_for(
            engine.run(
                "" if resume else options.get("prompt", "Do the work."),
                "build",
                "openrouter/test/model",
                options.get("mode", "build"),
                run,
            ),
            60,
        )
        assert all(s.process.returncode is not None for s in self.accessor.streams)
        work = Work(result, engine, events, permissions, questions)
        self.works.append(work)
        return work

    async def lose_worker(
        self, when: Callable[[], object], **options: Unpack[WorkOptions]
    ) -> None:
        """Begin a turn that is killed with its worker as soon as *when()* holds.

        Nothing the worker does afterwards counts: its writes are fenced.
        """
        lost = asyncio.create_task(self.work(**options))
        await poll_until(when, within=30)
        state = self.state
        self.accessor.streams[-1].kill()
        await self.accessor.streams[-1].aclose()
        await asyncio.gather(lost, return_exceptions=True)
        self.state = state

    @property
    def folder(self) -> Path:
        """Return what the workspace keeps of the chat."""
        return self.accessor.root / f".opencuria/harness/codex/{self.session}"

    @property
    def record(self) -> Path:
        """Return what Codex wrote down of the thread."""
        (found,) = self.folder.glob(f"config/sessions/*/*/*/*{self.binding.id}.jsonl")
        return found

    @property
    def recorded(self) -> str:
        """Return what Codex wrote down so far, which it does with a delay."""
        records = self.folder.glob("config/sessions/*/*/*/*.jsonl")
        return "".join(record.read_text(errors="replace") for record in records)

    @property
    def effects(self) -> list[str]:
        """Return what the calls did, in order."""
        written = self.accessor.root / "effects"
        return written.read_text().split() if written.exists() else []

    def shown(self) -> list[tuple[str, str]]:
        """Return what the chat learned of the calls, in order."""
        return [
            (event["type"].removeprefix("tool_"), event["call_id"])
            for event in self.events
            if event["type"].startswith("tool_") and event["type"] != "tool_output"
        ]

    def outputs(self) -> dict[str, str]:
        """Return the output of every completed call."""
        return {
            event["call_id"]: event["output"]
            for event in self.events
            if event["type"] == "tool_completed"
        }

    def text(self) -> str:
        """Return the text the chat got, piece by piece."""
        return "".join(
            event["delta"].get("text", "")
            for event in self.events
            if event["type"] == "part_updated"
        )


async def _at_once() -> None:
    """Answer immediately."""


def leaving(level: PauseLevel = PauseLevel.SAFE_POINT) -> PauseGate:
    """Return the gate of a run that is to leave at its first safe point.

    The run works from the start, like every run its tree counts.
    """
    gate = working()
    gate.request(level)
    return gate


def working() -> PauseGate:
    """Return the gate of a run nobody asked to leave yet."""
    gate = PauseGate()
    gate.begin()
    return gate


def wait_for_user(gate: PauseGate) -> Callable[[], Awaitable[None]]:
    """Return a user who never answers in this worker."""

    async def wait() -> None:
        await gate.rest(asyncio.Event().wait(), for_user=True)

    return wait


def moved(work: Work) -> bool:
    """Whether the turn goes on in another worker."""
    return work.result.finish_reason == HANDOVER_FINISH


class _HookedAppServer:
    """Keeps the hooks it is given, like the app-server's configuration."""

    def __init__(self) -> None:
        self.settings: dict[str, Any] = {}
        self.refuses = False
        self.trusts = True

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if self.refuses:
            raise CodexRPCError(method, -32600)
        if method == "config/batchWrite":
            for edit in params["edits"]:
                self.settings[edit["keyPath"]] = edit["value"]
            return {}
        assert method == "hooks/list"
        return {"data": [{"hooks": self._listed()}]}

    def _listed(self) -> list[dict[str, Any]]:
        trusted = self.settings.get("hooks.state") or {}
        return [
            {
                "key": kind,
                "currentHash": f"hash-{kind}",
                "statusMessage": group["hooks"][0]["statusMessage"],
                "trustStatus": "trusted"
                if self.trusts and trusted.get(kind) == {"trusted_hash": f"hash-{kind}"}
                else "untrusted",
            }
            for kind, (group,) in (self.settings.get("hooks") or {}).items()
        ] + [{"key": "own", "currentHash": "x", "trustStatus": "untrusted"}]

    @property
    def token(self) -> str:
        hooks = self.settings["hooks"]
        return next(iter(hooks.values()))[0]["hooks"][0]["statusMessage"]


class HeldHome:
    """One managed home and the hold in front of its app-server."""

    def __init__(self, root: Path) -> None:
        self.accessor = LocalAccessor(root / "workspace")
        home = f"/workspace/.opencuria/harness/codex/{uuid.uuid4()}/config"
        self.home = self.accessor.path(home)
        self.home.mkdir(parents=True)
        self.server = _HookedAppServer()
        self.hold = TurnHold(self.server, self.accessor, home, "/workspace")

    def markers(self) -> list[str]:
        return sorted(path.name for path in self.home.glob("hold-*"))

    def report(self, phase: str, kind: str, run: str, **fields: Any) -> None:
        self.hold.observe(
            f"hook/{phase}",
            {
                "threadId": "root",
                "run": {
                    "id": run,
                    "eventName": kind[0].lower() + kind[1:],
                    "statusMessage": self.server.token,
                    **fields,
                },
            },
        )
