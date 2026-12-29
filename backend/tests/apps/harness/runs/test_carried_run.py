"""Tests for the state a run takes along, which another release may read."""

from __future__ import annotations

import copy
import json
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import jsonschema
import pytest
from django.conf import settings

from apps.harness.contracts.handover import HandoverStateError
from apps.harness.contracts.steering import SteerEntry
from apps.harness.json_types import JsonObject
from apps.harness.models.sessions import HarnessSession
from apps.harness.runs.carried_run import (
    STATE_VERSION,
    CarriedRun,
    open_run,
    pack_run,
)
from common.utils import encrypt_value
from tests.apps.harness.support.helpers import TERSE

CONTRACT = settings.BASE_DIR.parent / "contracts/handover/run.schema.json"
#: The least a release may write.
LEAST: dict[str, Any] = {
    "v": 1,
    "engine": "native",
    "state": {},
    "run": {
        "mode": "build",
        "agent_name": "build",
        "model": "m",
        "reasoning_effort": "",
        "depth": 0,
        "max_depth": 3,
        "user_message_id": "",
    },
}


def _run(**context: Any) -> CarriedRun:
    session = HarnessSession(
        mode="plan", agent_name="build", model="m", reasoning_effort="high"
    )
    steer = SteerEntry("s-1", "more", datetime(2026, 1, 2, tzinfo=UTC), 7, TERSE)
    turn: Any = {"session": session, "depth": 1, "max_depth": 3}
    return CarriedRun.of(
        turn,
        {
            "user_message_id": uuid.UUID(int=5),
            "initiated_by_id": 7,
            "account_ids": {"openrouter": "account"},
            "provider_turn_id": uuid.UUID(int=6),
            "provider_turn_holder": "run:1",
            "text_part_id": "p-1",
            "tool_parts": {"call": "p-2"},
            **context,
        },
        steers=[steer],
        recordings=["/workspace/a.mp4"],
        title_holder="title:1",
    )


def _opened(document: object) -> Any:
    return open_run(encrypt_value(json.dumps(document)), "native")


def test_a_run_arrives_as_it_left():
    run = _run()
    packed = pack_run("native", {"step": 2}, run)
    arrived = _opened(packed)
    assert arrived.state == {"step": 2}
    assert arrived.run == replace(run, user_message_id=str(uuid.UUID(int=5)))
    assert arrived.run.steers[0].skills.context == TERSE.context
    assert arrived.run.parts() == {
        "text_part_id": "p-1",
        "reasoning_part_id": None,
        "tool_parts": {"call": "p-2"},
        "step_parts": {},
        "subtask_parts": {},
    }


def _closed(schema: Any) -> Any:
    """Return *schema* refusing every key it does not declare."""
    schema = copy.deepcopy(schema)
    for definition in schema["$defs"].values():
        definition.setdefault("additionalProperties", False)
    return schema


def test_the_contract_describes_all_of_it():
    schema = json.loads(CONTRACT.read_text())
    assert schema["x-constants"]["VERSION"]["value"] == STATE_VERSION
    native: JsonObject = {
        "step": 1,
        "messages": [],
        "usage": {},
        "last_step": {},
    }
    document = {"worker_to_worker": {"run": pack_run("native", native, _run())}}
    jsonschema.Draft202012Validator(_closed(schema)).validate(document)


def test_the_least_a_release_writes_is_enough():
    arrived = _opened(LEAST)
    assert arrived.run.steers == []
    assert arrived.run.provider_turn_id is None


def test_keys_of_a_later_release_are_ignored():
    document = copy.deepcopy(LEAST)
    document["mood"] = document["run"]["mood"] = "fine"
    assert _opened(document) == _opened(LEAST)


@pytest.mark.parametrize(
    "broken",
    [
        {**LEAST, "v": 2},
        {**LEAST, "engine": "codex"},
        {**LEAST, "run": {}},
        {key: value for key, value in LEAST.items() if key != "state"},
        [],
        "no object",
    ],
    ids=["version", "engine", "settings", "state", "list", "text"],
)
def test_what_cannot_be_read_is_never_guessed(broken):
    with pytest.raises(HandoverStateError) as refusal:
        _opened(broken)
    # A validation error would quote the conversation.
    assert refusal.value.__cause__ is None
    assert "send your message again" in str(refusal.value)


def test_a_state_of_another_key_or_engine_is_refused():
    with pytest.raises(HandoverStateError):
        open_run("not encrypted", "native")
    with pytest.raises(HandoverStateError):
        open_run(encrypt_value(json.dumps({**LEAST, "engine": "other"})), "other")
