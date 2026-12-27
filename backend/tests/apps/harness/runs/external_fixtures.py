"""External engines that follow a script and leave their worker like a CLI."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from apps.harness.contracts.engine import RunOptions, RunResult
from apps.harness.contracts.handover import HANDOVER_FINISH, RunPausing
from apps.harness.models.sessions import HarnessSession
from apps.harness.providers.base import Usage
from tests.apps.harness.engines.claude.service_fixtures import (
    FakeConnectionService,
    new_claude_session,
)
from tests.apps.harness.support.workers import Office, Worker


@dataclass
class ScriptedCli:
    """Asks its questions one after the other and repeats the answers.

    It stands for the engines of every worker; what an engine must know comes
    from its options alone.
    """

    questions: list[str]
    #: Whether an engine comes back to the question the last one left with.
    remembers: bool = True
    #: The state that went from one engine to the next.
    carried: list[object] = field(default_factory=list[object])
    #: The external session each engine was to go on with.
    sessions: list[str] = field(default_factory=list[str])

    def create(self, _harness_id: str, **ports: Any) -> _ScriptedRun:
        """Build the engine of one run in one worker."""
        self.sessions.append(ports["external_session_id"])
        return _ScriptedRun(self, ports)


@dataclass
class _ScriptedRun:
    """One engine; it holds a runner lease while it runs."""

    script: ScriptedCli
    ports: dict[str, Any]

    async def run(
        self, _prompt: str, _agent: str, _model: str, _mode: str, opts: RunOptions
    ) -> RunResult:
        """Work on the turn until it ends or leaves the worker."""
        lease = {"lease_id": str(uuid.uuid4()), "epoch": "epoch"}
        self.script.carried.append(opts.resume)
        await self.ports["on_owner"](lease, "reserved")
        try:
            return await self._work(opts)
        finally:
            await self.ports["on_owner"](lease, "released")

    async def _work(self, opts: RunOptions) -> RunResult:
        external_id = self.ports["external_session_id"] or str(uuid.uuid4())
        await self.ports["on_binding"](external_id, {"harness_id": "claude"})
        state = opts.resume or {}
        said = str(state.get("said", ""))
        answered = said.count(".")
        for number, question in enumerate(self.script.questions):
            if number < answered or (opts.resume and not self.script.remembers):
                continue
            assert opts.on_question is not None
            waiting = opts.on_question(
                questions=[{"question": question}],
                call_id=f"call-{number}",
                repeated=opts.resume is not None and number == answered,
            )
            try:
                [[answer]] = await waiting
            except RunPausing:
                return self._result(said, HANDOVER_FINISH, {"said": said})
            said += f"{answer}."
            await self.ports["emit"](
                {"type": "part_updated", "step": 1, "delta": {"text": f"{answer}."}}
            )
        return self._result(said, "stop")

    @staticmethod
    def _result(said: str, finish: str, state: Any = None) -> RunResult:
        return RunResult(
            output=said,
            steps=1,
            usage=Usage(10, 5, 15, 0.01),
            cost=0.01,
            finish_reason=finish,
            handover=state,
        )


def employ(office: Office, *questions: str) -> ScriptedCli:
    """Let the external runs of *office* ask *questions*."""
    script = ScriptedCli(list(questions))
    office.seams = {
        "engine_registry": script,
        "engine_connections": FakeConnectionService(uuid.uuid4()),
    }
    return script


async def begin_external(office: Office, worker: Worker) -> HarnessSession:
    """Start a run of the Claude engine and return its chat."""
    session = await new_claude_session(worker.service, office.workspace)
    await worker.service.start_run(session, "prompt", office.options(session))
    return session
