"""Claude turns that move between two workers of one installation.

Real are the services with their database and the pinned CLI with its shell; the
model and the workspace, a directory every worker sees, are not.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections import defaultdict
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from typing_extensions import override

from apps.harness.access.base import ExecResult
from apps.harness.access.file_types import FileContent
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.engines.shared.retelling import BROKE_OFF
from apps.harness.models.commands import HarnessExecutionHeartbeat
from apps.harness.models.sessions import HarnessSession
from apps.harness.repositories.engine_runs import INTERRUPTED_ERROR
from tests.apps.harness.engines.claude.claude_fixtures import (
    FakeProcessStream,
    LocalSseWorkspaceAccessor,
    require_pinned_cli,
)
from tests.apps.harness.engines.claude.cli_fixtures import FakeAnthropic
from tests.apps.harness.engines.claude.handover_fixtures import (
    ScriptedModel,
    bash,
    question,
    said,
)
from tests.apps.harness.engines.claude.service_fixtures import (
    FakeConnectionService,
    new_claude_session,
)
from tests.apps.harness.runs.handover_fixtures import office
from tests.apps.harness.support.fakes import FakeAccessor
from tests.apps.harness.support.workers import (
    Office,
    Worker,
    answer_of,
    is_ready,
    pending_permission,
    pending_question,
    run_of,
    transcript,
)

__all__ = ["office"]
pytestmark = pytest.mark.django_db(transaction=True)


@dataclass
class _Runner:
    """The runner behind the workspace: the CLI processes of every lease."""

    leases: defaultdict[str, list[FakeProcessStream]] = field(
        default_factory=lambda: defaultdict[str, list[FakeProcessStream]](list)
    )

    @property
    def running(self) -> list[FakeProcessStream]:
        """Return the CLIs that have not ended."""
        started = [stream for lease in self.leases.values() for stream in lease]
        return [stream for stream in started if stream.process.returncode is None]


class _Workplace(LocalSseWorkspaceAccessor):
    """What one worker sees of the workspace; it remembers nothing itself."""

    def __init__(self, root: Path, base_env: dict[str, str], runner: _Runner) -> None:
        super().__init__(root, base_env)
        self.runner = runner

    @override
    async def ensure_runtime_artifact(
        self, artifact_id: str, version: str
    ) -> dict[str, Any]:
        return {
            "ok": True,
            "path": f"/opt/opencuria/runtimes/claude-agent/{version}/claude",
        }

    @override
    async def open_process(self, launch: ProcessStreamLaunch) -> FakeProcessStream:
        if launch.owner is None:  # A managed helper program.
            return await super().open_process(launch)
        assert not self.runner.running, "two CLIs in one chat"
        stream = await super().open_process(launch)
        self.runner.leases[launch.owner["lease_id"]].append(stream)
        return stream

    @override
    async def desktop_action(
        self,
        action: str,
        args: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        if action == "release":  # It ends what the lease holds before it confirms.
            left = self.runner.leases[(args or {})["lease_id"]]
            await asyncio.gather(*(stream.aclose() for stream in left))
        answer = await super().desktop_action(action, args, timeout)
        return {**answer, "epoch": self.lease_epoch}

    @override
    async def read_file(self, path: str, max_size: int | None = None) -> FileContent:
        content = self.real_path(path).read_bytes()
        part = content if max_size is None else content[:max_size]
        return FileContent(part, size=len(content), truncated=len(part) < len(content))

    @override
    async def exec_wait(
        self,
        command: list[str] | str,
        workdir: str = "/workspace",
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> ExecResult:
        if isinstance(command, list):
            return await super().exec_wait(command, workdir, env, timeout)
        return await FakeAccessor._exec(self, command, workdir)


@pytest.fixture
def runner() -> _Runner:
    """Return the runner every worker reaches the workspace through."""
    return _Runner()


@pytest.fixture
def asked() -> list[dict[str, Any]]:
    """Return what the CLIs send to the model, in order."""
    return []


@pytest.fixture
async def desk(
    office: Office, tmp_path: Path, runner: _Runner, asked: list[dict[str, Any]]
) -> AsyncGenerator[Path]:
    """Let the workers of *office* run the real CLI; return its workspace."""
    await require_pinned_cli()
    model = ScriptedModel(
        [
            [bash("one"), question("Go on?")],
            [bash("two", " #ask")],
            [bash("three")],
        ]
    )

    def respond(payload: dict[str, Any], number: int) -> bytes:
        if payload.get("tools"):
            asked.append(payload)
        return model(payload, number)

    server, port = await FakeAnthropic("", {}, {"responder": respond}).serve()
    (tmp_path / "workspace").mkdir()

    async def accessor(_workspace_id: str) -> _Workplace:
        environment = {
            "HOME": str(tmp_path),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}",
            "MCP_TIMEOUT": "20000",
        }
        return _Workplace(tmp_path, environment, runner)

    office.seams = {
        "accessor_factory": accessor,
        "engine_connections": FakeConnectionService(uuid.uuid4()),
    }
    try:
        yield tmp_path / "workspace"
        for worker in office.workers:
            await worker.service.shutdown_runs()
    finally:
        await server.cleanup()


async def _begin(office: Office, worker: Worker) -> HarnessSession:
    session = await new_claude_session(worker.service, office.workspace)
    await worker.service.start_run(session, "prompt", office.options(session))
    return session


@pytest.mark.parametrize("moves", [False, True], ids=["stays", "moves"])
async def test_a_turn_shows_the_same_wherever_it_goes_on(
    office: Office, desk: Path, moves: bool
) -> None:
    """The user answers after the worker changed, and allows after the next one."""
    worker = await office.open()
    chat = await _begin(office, worker)

    async def move(worker: Worker) -> Worker:
        if not moves:
            return worker
        new = await office.open()
        await worker.send_away()
        assert await is_ready(chat)
        await new.handovers.adopt_ready()
        return new

    question = await pending_question(chat)
    worker = await move(worker)
    await worker.reply(question, "yes")
    wanted = await pending_permission(chat)
    worker = await move(worker)
    await worker.allow(wanted)
    answer = await worker.finished(chat)

    assert (answer.content, answer.finish, answer.error) == (
        "fixture answer",
        "stop",
        "",
    )
    assert (desk / "effects").read_text().split() == ["one", "two", "three"]
    run = await run_of(chat)
    assert (run.status, run.handover_count) == ("completed", 2 if moves else 0)
    shown = await transcript(chat)
    assert {state for _, state, _ in shown} == {"completed"}
    assert [(kind, text) for kind, _, text in shown if "step" not in kind] == [
        ("tool", "did one"),
        ("tool", '{"answers": [["yes"]]}'),
        ("tool", "did two"),
        ("tool", "did three"),
        ("text", "fixture answer"),
    ]
    await chat.arefresh_from_db()
    assert chat.engine_state["session"]["open"] is False


async def test_a_turn_stopped_between_two_workers_goes_on_with_a_message(
    office: Office, desk: Path
) -> None:
    """Its session is in order, so the conversation keeps what it knows."""
    old = await office.open()
    chat = await _begin(office, old)
    await pending_question(chat)
    new = await office.open()
    await old.send_away()
    async with new.handovers.attending(chat.id):
        await new.service.abort_run(chat.id)
    answer = await answer_of(chat)
    assert (answer.finish, answer.session.status) == ("aborted", "idle")
    await chat.arefresh_from_db()
    session = chat.engine_state["session"]
    assert (bool(session["id"]), session["open"]) == (True, False)

    await new.service.start_run(chat, "Go on.", office.options(chat))
    await new.allow(await pending_permission(chat))
    answer = await new.finished(chat)
    assert (answer.finish, answer.error) == ("stop", "")
    await chat.arefresh_from_db()
    assert chat.engine_state["session"] == session
    assert (desk / "effects").read_text().split() == ["one", "two", "three"]


async def test_a_chat_goes_on_after_its_worker_was_killed(
    office: Office, desk: Path, runner: _Runner, asked: list[dict[str, Any]]
) -> None:
    """The CLI of the dead worker ends before a new one goes on in its session."""
    old = await office.open()
    chat = await _begin(office, old)
    await pending_question(chat)
    await chat.arefresh_from_db()
    lost = chat.engine_state["session"]
    assert (bool(lost["id"]), lost["open"]) == (True, True)
    assert len(runner.running) == 1

    new = await office.open()
    await HarnessExecutionHeartbeat.objects.filter(owner_id=old.id).adelete()
    broken = await answer_of(chat)
    await new.service.start_run(chat, "Go on.", office.options(chat))
    await broken.arefresh_from_db()
    assert broken.error == INTERRUPTED_ERROR

    await new.allow(await pending_permission(chat))
    answer = await new.finished(chat)
    assert (answer.content, answer.finish, answer.error) == (
        "fixture answer",
        "stop",
        "",
    )
    assert (desk / "effects").read_text().split() == ["one", "two", "three"]
    await chat.arefresh_from_db()
    assert chat.engine_state["session"] == {"id": lost["id"], "open": False}
    assert "echo one" in str(asked[1]["messages"])
    assert BROKE_OFF in said(asked[1])
