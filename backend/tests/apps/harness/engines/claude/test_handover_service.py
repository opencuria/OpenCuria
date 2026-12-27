"""Claude turns that move between two workers of one installation.

Real are the services with their database and the pinned CLI with its shell; the
model and the workspace, a directory every worker sees, are not.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import pytest
from typing_extensions import override

from apps.harness.access.base import ExecResult
from apps.harness.access.file_types import FileContent
from apps.harness.models.sessions import HarnessSession
from tests.apps.harness.engines.claude.claude_fixtures import (
    LocalSseWorkspaceAccessor,
    require_pinned_cli,
)
from tests.apps.harness.engines.claude.cli_fixtures import (
    FakeAnthropic,
    api_calls_message,
    api_final_message,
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
    is_ready,
    pending_permission,
    pending_question,
    run_of,
    transcript,
)

__all__ = ["office"]
pytestmark = pytest.mark.django_db(transaction=True)

QUESTION = "mcp__opencuria__question"

Call = tuple[str, dict[str, Any]]


def _bash(name: str, more: str = "") -> Call:
    """Return a call whose one effect is a line in the workspace's effects file."""
    return "Bash", {"command": f"echo {name} >> effects; echo did {name}{more}"}


class _Workplace(LocalSseWorkspaceAccessor):
    """What one worker sees of the workspace; it remembers nothing itself."""

    @override
    async def ensure_runtime_artifact(
        self, artifact_id: str, version: str
    ) -> dict[str, Any]:
        return {
            "ok": True,
            "path": f"/opt/opencuria/runtimes/claude-agent/{version}/claude",
        }

    @override
    async def desktop_action(
        self,
        action: str,
        args: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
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


class _Model:
    """Makes the calls of its messages in turn and answers after the last one."""

    def __init__(self, *messages: list[Call]) -> None:
        self.messages = list(messages)
        self.sent = 0

    def __call__(self, payload: dict[str, Any], number: int) -> bytes:
        if not payload.get("tools"):
            return api_final_message(f"side-{number}")
        self.sent += 1
        if self.sent > len(self.messages):
            return api_final_message(f"final-{self.sent}")
        return api_calls_message(
            f"msg-{self.sent}",
            [
                (f"call-{self.sent}-{index}", *call)
                for index, call in enumerate(self.messages[self.sent - 1])
            ],
        )


@pytest.fixture
async def desk(office: Office, tmp_path: Path) -> AsyncGenerator[Path]:
    """Let the workers of *office* run the real CLI; return its workspace."""
    await require_pinned_cli()
    model = _Model(
        [_bash("one"), (QUESTION, {"questions": [{"question": "Go on?"}]})],
        [_bash("two", " #ask")],
        [_bash("three")],
    )
    endpoint = FakeAnthropic("", {}, {"responder": model})
    server, port = await endpoint.serve()
    (tmp_path / "workspace").mkdir()

    async def accessor(_workspace_id: str) -> _Workplace:
        environment = {
            "HOME": str(tmp_path),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}",
            "MCP_TIMEOUT": "20000",
        }
        return _Workplace(tmp_path, environment)

    office.seams = {
        "accessor_factory": accessor,
        "engine_connections": FakeConnectionService(uuid.uuid4()),
    }
    try:
        yield tmp_path / "workspace"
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

    asked = await pending_question(chat)
    worker = await move(worker)
    await worker.reply(asked, "yes")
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
