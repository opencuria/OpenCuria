"""Codex turns that move between two workers of one installation.

Real are the services with their database and the pinned app-server with its
shell; the model and the workspace, a directory every worker sees, are not.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from asgiref.sync import sync_to_async

from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.agents.definitions import AGENT_DEFINITIONS
from apps.harness.contracts.runs import NewSession
from apps.harness.engines.codex.continuation import BROKE_OFF
from apps.harness.models.commands import HarnessExecutionHeartbeat
from apps.harness.models.engine_runs import HarnessTranscriptBatch
from apps.harness.models.sessions import HarnessSession
from apps.harness.repositories.engine_runs import INTERRUPTED_ERROR
from tests.apps.harness.engines.codex.codex_fixtures import PINNED, ByteStream
from tests.apps.harness.engines.codex.handover_fixtures import (
    ModelServer,
    ScriptedModel,
    bash,
    question,
    write,
)
from tests.apps.harness.engines.codex.service_fixtures import (
    NoPluginRuntime,
    ServiceAccessor,
    connect_provider,
)
from tests.apps.harness.runs.handover_fixtures import office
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


@pytest.fixture
def model() -> ScriptedModel:
    """Return a model that asks the user for an answer, then for a permission."""
    return ScriptedModel(
        [
            ["One. ", bash("one"), question("Go on?")],
            ["Two. ", write("two")],
            ["Three. ", bash("three")],
        ]
    )


@pytest.fixture
def workspace(tmp_path: Path) -> ServiceAccessor:
    """Return the workspace every worker sees."""
    return ServiceAccessor(tmp_path / "workspace")


@pytest.fixture
async def desk(
    office: Office,
    model: ScriptedModel,
    workspace: ServiceAccessor,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncGenerator[Path]:
    """Let the workers of *office* run the real Codex; return its workspace."""
    if not PINNED.exists():
        pytest.skip("Pinned Codex binary unavailable; set OPENCURIA_TEST_CODEX_BINARY")
    monkeypatch.setitem(AGENT_DEFINITIONS["build"].permissions, "edit", "ask")

    async def access(_workspace_id: str) -> ServiceAccessor:
        return workspace

    office.seams = {"accessor_factory": access, "plugin_runtime": NoPluginRuntime()}
    async with ModelServer(model) as server:
        await sync_to_async(connect_provider)(
            office.workspace, monkeypatch, server.port
        )
        yield workspace.root
        for worker in office.workers:
            await worker.service.shutdown_runs()


async def _begin(office: Office, worker: Worker) -> HarnessSession:
    session = await sync_to_async(worker.service.create_session)(
        NewSession(
            workspace_id=office.workspace.id,
            organization_id=office.workspace.organization_id,
            user_id=office.workspace.created_by_id,
            prompt="prompt",
            harness_id="codex",
            model="openrouter/acme/local",
        )
    )
    await worker.service.start_run(session, "prompt", office.options(session))
    return session


async def _replace(office: Office, worker: Worker, chat: HarnessSession) -> Worker:
    """Move the run of *chat* from *worker* to a new one."""
    new = await office.open()
    await worker.send_away()
    assert await is_ready(chat)
    await new.handovers.adopt_ready()
    return new


@pytest.mark.parametrize("moves", [False, True], ids=["stays", "moves"])
async def test_a_turn_shows_the_same_wherever_it_goes_on(
    office: Office, desk: Path, moves: bool
) -> None:
    """The user answers after the worker changed, and allows after the next one."""
    worker = await office.open()
    chat = await _begin(office, worker)
    asked = await pending_question(chat)
    if moves:
        worker = await _replace(office, worker, chat)
    await worker.reply(asked, "yes")
    wanted = await pending_permission(chat)
    if moves:
        worker = await _replace(office, worker, chat)
    await worker.allow(wanted)
    answer = await worker.finished(chat)

    assert (answer.content, answer.finish, answer.error) == (
        "One. Two. Three. Done.",
        "stop",
        "",
    )
    assert (desk / "effects").read_text().split() == ["one", "three"]
    assert (desk / "two").read_text() == "two"
    assert answer.tokens["total"] == 15 * (6 if moves else 4)
    run = await run_of(chat)
    assert (run.status, run.handover_count) == ("completed", 2 if moves else 0)
    shown = await transcript(chat)
    assert {state for _, state, _ in shown} == {"completed"}
    parts = [(kind, text) for kind, _, text in shown if "step" not in kind]
    calls = [["tool", "tool"], ["tool", "patch"], ["tool"], []]
    assert [kind for kind, _ in parts] == [
        kind for made in calls for kind in ("text", *made)
    ]
    # Codex begins the calls of one step at the same time.
    assert ("tool", '{"answers": [["yes"]]}') in parts[1:3]
    await chat.arefresh_from_db()
    assert chat.engine_state["codex_dirty"] is False
    assert await HarnessTranscriptBatch.objects.filter(session=chat).acount() == 1


async def test_a_turn_stopped_between_two_workers_goes_on_with_a_message(
    office: Office, desk: Path
) -> None:
    """Its thread is in order, so the conversation keeps what it knows."""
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
    thread = chat.external_session_id
    assert (bool(thread), chat.engine_state["codex_dirty"]) == (True, False)

    await new.service.start_run(chat, "Go on.", office.options(chat))
    await new.allow(await pending_permission(chat))
    answer = await new.finished(chat)
    assert (answer.finish, answer.error) == ("stop", "")
    await chat.arefresh_from_db()
    assert chat.external_session_id == thread
    assert (desk / "effects").read_text().split() == ["one", "three"]


async def test_a_chat_goes_on_after_its_worker_was_killed(
    office: Office,
    desk: Path,
    workspace: ServiceAccessor,
    model: ScriptedModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Codex of the dead worker ends before a new one begins a new thread."""
    old = await office.open()
    chat = await _begin(office, old)
    await pending_question(chat)
    await chat.arefresh_from_db()
    lost = chat.external_session_id
    assert (bool(lost), chat.engine_state["codex_dirty"]) == (True, True)
    left, open_process = workspace.streams[-1], workspace.open_process
    assert left.process.returncode is None

    async def alone(launch: ProcessStreamLaunch) -> ByteStream:
        assert left.process.returncode is not None, "two Codex in one chat"
        return await open_process(launch)

    monkeypatch.setattr(workspace, "open_process", alone)
    new = await office.open()
    await HarnessExecutionHeartbeat.objects.filter(owner_id=old.id).adelete()
    workspace.lost_worker = True
    broken = await answer_of(chat)
    await new.service.start_run(chat, "Go on.", office.options(chat))
    await broken.arefresh_from_db()
    assert (broken.content, broken.error) == ("One. ", INTERRUPTED_ERROR)

    await new.allow(await pending_permission(chat))
    answer = await new.finished(chat)
    assert (answer.content, answer.finish, answer.error) == (
        "Two. Three. Done.",
        "stop",
        "",
    )
    assert (desk / "effects").read_text().split() == ["one", "three"]
    await chat.arefresh_from_db()
    assert chat.external_session_id not in {"", lost}
    assert chat.engine_state["codex_dirty"] is False
    assert await HarnessTranscriptBatch.objects.filter(session=chat).acount() == 1
    told = str(model.requests[1]["input"][-1])
    assert all(text in told for text in ("One. ", "echo one", BROKE_OFF))
