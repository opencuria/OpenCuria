"""Control commands reach a run only through the worker that still owns it."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock

import pytest
from asgiref.sync import sync_to_async

from apps.harness.contracts.runs import StartRunOptions
from apps.harness.execution.commands import HarnessCommandDispatcher
from apps.harness.json_types import JsonObject
from apps.harness.models.engine_runs import HarnessRun
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.permissions.repositories import PermissionRequestRepository
from apps.harness.repositories.commands import SteeringSnapshotRepository
from apps.harness.repositories.interactions import QuestionRequestRepository
from apps.harness.repositories.run_fence import RunOwnershipLostError
from apps.harness.services import HarnessService
from common.exceptions import ConflictError, NotFoundError
from common.write_fence import current_write_fence
from tests.apps.harness.execution.commands_fixtures import HeldProvider, move
from tests.apps.harness.support.helpers import create_session, poll_until

pytestmark = pytest.mark.django_db(transaction=True)


@dataclass
class DrivenRun:
    """A run whose provider has not answered yet, and the worker's dispatcher."""

    service: HarnessService
    dispatcher: HarnessCommandDispatcher
    session: HarnessSession
    assistant: HarnessMessage

    async def execute(self, kind: str, **payload: Any) -> Any:
        command: JsonObject = {"session_id": str(self.session.id), **payload}
        return await self.dispatcher.execute(kind, command)

    async def saved_queue(self) -> list[str]:
        """The queued messages a reconnecting client is told about."""
        entries = await sync_to_async(SteeringSnapshotRepository.get)(self.session.id)
        return [entry["content"] for entry in entries]

    async def taken_over(self) -> None:
        """Give the run to another worker while this one does not notice."""
        run = await sync_to_async(HarnessRun.objects.get)(session=self.session)
        await sync_to_async(move)(run, uuid.uuid4())

    async def settled(self) -> bool:
        """Whether this worker has ended the run and all work it left behind."""
        return not (self.service.local_runs.busy or self.service.background.busy)

    def gate_fields(self) -> dict[str, Any]:
        return {
            "organization_id": self.session.organization_id,
            "workspace_id": self.session.workspace_id,
            "session_id": self.session.id,
            "message_id": self.assistant.id,
        }


@pytest.fixture
async def driven(harness_workspace: Any) -> AsyncIterator[DrivenRun]:
    provider = HeldProvider()
    service = HarnessService(provider_factory=lambda _org: provider, emit=AsyncMock())
    session = await sync_to_async(create_session)(harness_workspace)
    assistant = await service.start_run(
        session, "hello", StartRunOptions(organization_id=session.organization_id)
    )
    await asyncio.wait_for(provider.entered.wait(), 3)
    try:
        yield DrivenRun(service, HarnessCommandDispatcher(service), session, assistant)
    finally:
        await service.shutdown_runs()


async def test_the_owner_queues_and_withdraws_messages(driven: DrivenRun) -> None:
    steer = await driven.execute("steer", prompt="also this")
    assert steer["content"] == "also this"
    assert await driven.saved_queue() == ["also this"]

    withdrawn = await driven.execute("withdraw", steer_id=steer["id"])
    assert withdrawn == steer
    assert await driven.saved_queue() == []
    with pytest.raises(NotFoundError):
        await driven.execute("withdraw", steer_id=steer["id"])
    assert current_write_fence() is None


async def test_a_message_for_a_run_that_moved_is_not_stored(driven: DrivenRun) -> None:
    kept = await driven.execute("steer", prompt="before")
    await driven.taken_over()

    with pytest.raises(RunOwnershipLostError):
        await driven.execute("steer", prompt="after")
    with pytest.raises(RunOwnershipLostError):
        await driven.execute("withdraw", steer_id=kept["id"])
    assert await driven.saved_queue() == ["before"]


async def test_the_worker_that_lost_a_run_never_sends_its_messages_on(
    driven: DrivenRun,
) -> None:
    """The new owner delivers them; a follow-up here would send them twice."""
    await driven.execute("steer", prompt="before")
    await driven.taken_over()
    with pytest.raises(RunOwnershipLostError):
        await driven.execute("steer", prompt="after")

    driven.service.local_runs.end_lost()
    await poll_until(driven.settled)
    messages = HarnessMessage.objects.filter(session=driven.session)
    assert await sync_to_async(messages.count)() == 2
    assert await driven.saved_queue() == ["before"]
    with pytest.raises(ConflictError) as refused:
        await driven.execute("steer", prompt="too late")
    assert refused.value.code == "no_active_run"


@pytest.mark.parametrize("moved", [False, True])
async def test_only_the_owner_answers_a_permission_request(
    driven: DrivenRun, moved: bool
) -> None:
    gate = await sync_to_async(PermissionRequestRepository.create)(
        **driven.gate_fields(), tool="bash", pattern="ls"
    )
    answer = {"request_id": str(gate.id), "response": "once"}
    if moved:
        await driven.taken_over()
        with pytest.raises(RunOwnershipLostError):
            await driven.execute("permission", **answer)
    else:
        reply = await driven.execute("permission", **answer)
        assert reply["decision"] == "allow"
    await sync_to_async(gate.refresh_from_db)()
    assert (gate.status == "pending") is moved


@pytest.mark.parametrize("moved", [False, True])
async def test_only_the_owner_answers_a_question(
    driven: DrivenRun, moved: bool
) -> None:
    question = await sync_to_async(QuestionRequestRepository.create)(
        **driven.gate_fields(), questions=[{"question": "Why?"}]
    )
    answer = {"question_id": str(question.id), "answers": [["Because"]]}
    if moved:
        await driven.taken_over()
        with pytest.raises(RunOwnershipLostError):
            await driven.execute("question", **answer)
    else:
        await driven.execute("question", **answer)
    await sync_to_async(question.refresh_from_db)()
    assert (question.status == "pending") is moved
