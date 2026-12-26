"""Queued prompts retain a coherent engine configuration across API races."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from apps.harness.contracts.runs import (
    DEFAULT_START_RUN_OPTIONS,
    EditOptions,
)
from apps.harness.execution.commands import HarnessCommandDispatcher
from apps.harness.json_types import JsonObject
from apps.harness.models.sessions import HarnessSession
from apps.harness.runs.settings_snapshot import RunSettingsSnapshot
from common.exceptions import ConflictError
from tests.apps.harness.execution.commands_fixtures import service_double


def session() -> HarnessSession:
    return HarnessSession(
        id=uuid.uuid4(),
        mode="build",
        agent_name="build",
        model="first-model",
        reasoning_effort="high",
        harness_id="native",
    )


async def test_queued_prompt_rejects_changed_configuration_before_execution():
    current = session()
    snapshot = RunSettingsSnapshot.capture(current)
    payload: JsonObject = {
        "session_id": str(current.id),
        "prompt": "first prompt",
        "expected_settings": snapshot.to_payload(),
    }
    current.model = "second-model"
    start_run = AsyncMock()
    service = service_double(
        conversations=SimpleNamespace(get_session=Mock(return_value=current)),
        start_run=start_run,
    )
    with pytest.raises(ConflictError) as caught:
        await HarnessCommandDispatcher(service).execute("start", payload)
    assert caught.value.code == "run_configuration_changed"
    start_run.assert_not_awaited()


async def test_unchanged_configuration_reaches_execution_once():
    current = session()
    start_run = AsyncMock(return_value=SimpleNamespace(id=uuid.uuid4()))
    service = service_double(
        conversations=SimpleNamespace(get_session=Mock(return_value=current)),
        start_run=start_run,
    )
    await HarnessCommandDispatcher(service).execute(
        "start",
        {
            "session_id": str(current.id),
            "prompt": "first prompt",
            "expected_settings": RunSettingsSnapshot.capture(current).to_payload(),
        },
    )
    start_run.assert_awaited_once_with(
        current, "first prompt", DEFAULT_START_RUN_OPTIONS
    )


def test_a_snapshot_survives_the_durable_command():
    snapshot = RunSettingsSnapshot.capture(session())
    assert RunSettingsSnapshot.from_payload(snapshot.to_payload()) == snapshot


@pytest.mark.parametrize("value", [None, {}, {"mode": "build"}])
def test_invalid_persisted_snapshot_is_rejected(value):
    with pytest.raises(ValueError, match="Invalid run settings snapshot"):
        RunSettingsSnapshot.from_payload(value)


async def test_omitted_edit_overrides_retain_submission_defaults(monkeypatch):
    from apps.harness.execution.commands import RemoteHarnessService
    from apps.harness.repositories.messages import HarnessMessageRepository

    current = session()
    result = SimpleNamespace(id=uuid.uuid4())
    client = Mock(call=AsyncMock(return_value=str(result.id)))
    reads = service_double(
        sessions=Mock(),
        messages=Mock(),
        parts=Mock(),
        conversations=SimpleNamespace(get_session=Mock(return_value=current)),
        conversation_events=Mock(),
        session_settings=Mock(),
        workspace_admission=Mock(),
        metadata=Mock(),
        interactions=Mock(),
    )
    monkeypatch.setattr(
        HarnessMessageRepository, "get_by_id", Mock(return_value=result)
    )
    remote = RemoteHarnessService(reads, client=client)
    assert (
        await remote.edit_user_message(
            current.id,
            prompt="edit",
            message_id=uuid.uuid4(),
            options=EditOptions(
                user_id=1, mode=None, model=None, reasoning_effort=None, skill_ids=None
            ),
        )
        is result
    )
    submitted = client.call.await_args.args[1]["options"]
    assert submitted["mode"] == "build"
    assert submitted["model"] == "first-model"
    assert submitted["reasoning_effort"] == "high"
    # None: the execution owner keeps the skills of the edited message.
    assert submitted["skill_ids"] is None
