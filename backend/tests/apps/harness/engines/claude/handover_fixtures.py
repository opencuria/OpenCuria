"""Turns of the real pinned Claude CLI that end in one worker and go on in another.

Each run gets an engine, a workspace accessor and a CLI process of its own, like in
two workers; the workspace, with the transcript in it, is the same.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Unpack

from apps.harness.contracts.handover import HANDOVER_FINISH
from apps.harness.engines.shared.session import SessionBinding, read_binding
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.tools import default_tool_registry
from tests.apps.harness.engines.claude.claude_fixtures import require_pinned_cli
from tests.apps.harness.engines.claude.cli_fixtures import (
    CliFixtureOptions,
    CliRun,
    api_calls_message,
    api_final_message,
    run_local_cli_fixture,
)
from tests.apps.harness.support.helpers import poll_until

SESSION = "f0f3dbcf-3a0e-4a52-9b1e-6a1bb7ad5e22"
QUESTION = "mcp__opencuria__question"
ASK = PermissionEvaluator(global_rules={"bash": {"*": "allow", "* #ask": "ask"}})

Call = tuple[str, dict[str, Any]]


def bash(name: str, more: str = "") -> Call:
    """Return a call whose one effect is a line in the workspace's effects file."""
    return "Bash", {"command": f"echo {name} >> effects; echo did {name}{more}"}


def question(text: str) -> Call:
    """Return a question to the user."""
    options = [{"label": "yes"}, {"label": "no"}]
    return QUESTION, {"questions": [{"question": text, "options": options}]}


def results(payload: dict[str, Any]) -> dict[str, str]:
    """Return the text of every tool result in a request of the CLI."""
    return {
        str(block["tool_use_id"]): json.dumps(block.get("content"))
        for message in payload["messages"]
        if isinstance(message["content"], list)
        for block in message["content"]
        if block.get("type") == "tool_result"
    }


def said(payload: dict[str, Any]) -> str:
    """Return what the user said last in a request of the CLI."""
    last = [item for item in payload["messages"] if item["role"] == "user"][-1]
    if isinstance(last["content"], str):
        return last["content"]
    return "".join(block.get("text", "") for block in last["content"])


@dataclass
class ScriptedModel:
    """Makes the calls of its messages in turn and answers after the last one.

    Told that a call was put off, it asks for it again under a new id.
    """

    messages: list[list[Call]]
    asks_again: bool = True
    name: str = "call"
    #: Calls of each message it sent, by id.
    sent: list[dict[str, Call]] = field(default_factory=list[dict[str, Call]])

    def __call__(self, payload: dict[str, Any], number: int) -> bytes:
        if not payload.get("tools"):
            return api_final_message(f"side-{number}")
        number = len(self.sent) + 1
        known = results(payload)
        last = self.sent[-1] if self.sent else {}
        assert last.keys() <= known.keys(), "every call has a result"
        refused = [call for key, call in last.items() if "hook deferred" in known[key]]
        if refused and self.asks_again:
            calls = refused
        elif self.messages:
            calls = self.messages.pop(0)
        else:
            return api_final_message(f"final-{number}")
        made = {
            f"{self.name}-{number}-{index}": call for index, call in enumerate(calls)
        }
        self.sent.append(made)
        return api_calls_message(
            f"msg-{self.name}-{number}", [(key, *call) for key, call in made.items()]
        )


@dataclass
class MovingTurn:
    """One turn of a session and the runs that work on it, one worker each."""

    tmp_path: Path
    model: Callable[[dict[str, Any], int], bytes]
    #: What the chat stored about its session, in order.
    states: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    runs: list[CliRun] = field(default_factory=list[CliRun])
    requests: int = 0

    async def work(self, **options: Unpack[CliFixtureOptions]) -> CliRun:
        """Begin the turn, or go on with it where the last run left it."""
        await require_pinned_cli()
        begun = self.requests

        def respond(payload: dict[str, Any], _number: int) -> bytes:
            self.requests += 1
            return self.model(payload, self.requests)

        if self.runs and "prompt" not in options:
            left = json.loads(json.dumps(self.runs[-1].result.handover))
            options.setdefault("resume", left)
            options["prompt"] = ""
        options.setdefault("evaluator", ASK)
        if self.states:
            options["engine_state"] = {
                **self.states[-1],
                **options.get("engine_state", {}),
            }
        options.update(states=self.states, session_id=SESSION, responder=respond)
        run = await run_local_cli_fixture(
            self.tmp_path,
            tool_name="",
            tool_arguments={},
            tools=default_tool_registry(),
            **options,
        )
        assert self.requests > begun or run.result.finish_reason == HANDOVER_FINISH
        self.runs.append(run)
        return run

    async def lose_worker(
        self, when: Callable[[], object], **options: Unpack[CliFixtureOptions]
    ) -> None:
        """Begin a turn whose CLI is killed with its worker as soon as *when()* holds.

        Nothing the worker does afterwards counts: its writes are fenced.
        """
        opened: list[dict[str, Any]] = []
        options["opened"] = opened
        lost = asyncio.create_task(self.work(**options))
        await poll_until(when, within=30)
        states = list(self.states)
        opened[-1]["stream"].process.kill()
        await asyncio.gather(lost, return_exceptions=True)
        self.states[:] = states

    @property
    def folder(self) -> Path:
        """Return what the workspace keeps of the chat."""
        return self.tmp_path / f"workspace/.opencuria/harness/claude/{SESSION}"

    @property
    def binding(self) -> SessionBinding:
        """Return the session the chat goes on with."""
        return read_binding(self.states[-1], "")

    @property
    def transcript(self) -> Path:
        """Return what the CLI wrote down of the conversation."""
        (found,) = self.folder.glob(f"config/projects/*/{self.binding.id}.jsonl")
        return found

    @property
    def recorded(self) -> str:
        """Return what the CLI wrote down of its messages, which it does with a delay.

        It notes before that a call starts; a session does not go on from that alone.
        """
        lines = [
            line
            for record in self.folder.glob("config/projects/*/*.jsonl")
            for line in record.read_text(errors="replace").splitlines()
        ]
        return "\n".join(line for line in lines if '"parentUuid":' in line)

    @property
    def effects(self) -> list[str]:
        """Return what the calls did, in order."""
        written = self.tmp_path / "workspace" / "effects"
        return written.read_text().split() if written.exists() else []

    def shown(self) -> list[tuple[str, str]]:
        """Return what the chat learned of the calls, in order."""
        return [
            (event["type"].removeprefix("tool_"), event["call_id"])
            for run in self.runs
            for event in run.events
            if event["type"].startswith("tool_") and event["type"] != "tool_output"
        ]

    def outputs(self) -> dict[str, str]:
        """Return what the chat shows of the results, by call."""
        return {
            event["call_id"]: event["output"]
            for run in self.runs
            for event in run.events
            if event["type"] == "tool_completed"
        }
