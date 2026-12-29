"""Tests for the state of a Claude turn between two workers."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import jsonschema
import pytest
from django.conf import settings

from apps.harness.contracts.handover import HandoverStateError
from apps.harness.engines.claude.carry import ClaudeState, open_turn, pack_turn
from apps.harness.engines.claude.deferred_calls import DeferredCall
from apps.harness.providers.base import Usage
from tests.apps.harness.support.helpers import TERSE, queued_message

CONTRACT = settings.BASE_DIR.parent / "contracts/handover/run.schema.json"

LEAST = ClaudeState(
    transcript="session",
    pending=DeferredCall("a", "a", "Bash", "i-a", "bash", 2),
    step=2,
    message_id="m-1",
    message_usage=Usage(1, 2, 3, 0.1),
    finished_usage=Usage(4, 5, 6, 0.2),
    usage=Usage(10, 20, 30, 0.5),
    cli_cost=0.75,
)
FULL = replace(
    LEAST,
    turns=7,
    refused=[
        DeferredCall(
            "c", "b", "Bash", "i-b", "bash", 2, queued=True, asked=True, deferrals=3
        ),
        DeferredCall("d", "d", "Read", "i-d", "read", 2, started=True),
    ],
    once_approved=[("bash", "ls")],
    arrived=[queued_message("more", TERSE)],
    skills=["deploy"],
)


def _carried(state: ClaudeState) -> Any:
    """Return *state* as the next worker reads it from the database."""
    return json.loads(json.dumps(pack_turn(state)))


@pytest.mark.parametrize("state", [LEAST, FULL])
def test_a_state_arrives_as_it_was(state):
    assert open_turn(_carried(state), "session") == state


@pytest.mark.parametrize("state", [LEAST, FULL])
def test_the_contract_describes_the_state(state):
    """Every key a release writes is declared there."""
    schema = json.loads(CONTRACT.read_text())
    for definition in schema["$defs"].values():
        definition.setdefault("additionalProperties", False)
    jsonschema.Draft202012Validator(
        {"$ref": "#/$defs/ClaudeState", "$defs": schema["$defs"]}
    ).validate(_carried(state))


def test_a_state_of_another_release_is_read():
    """It may lack what this one knows and hold what only a later one does."""
    packed = _carried(LEAST)
    for key in ("turns", "refused", "once_approved", "arrived", "skills"):
        del packed[key]
    for key in ("queued", "asked", "started", "deferrals"):
        del packed["pending"][key]
    packed["mood"] = packed["pending"]["mood"] = "fine"
    assert open_turn(packed, "session") == LEAST


@pytest.mark.parametrize(
    "broken", [{"step": "many"}, {"pending": None}, {"refused": [{}]}, {"usage": 3}]
)
def test_a_state_that_cannot_be_read_is_refused_without_quoting_it(broken):
    with pytest.raises(HandoverStateError) as refusal:
        open_turn({**_carried(FULL), **broken}, "session")
    assert refusal.value.__cause__ is None


def test_a_state_of_another_transcript_is_refused():
    """The run's session was bound anew; the call would run in the wrong chat."""
    with pytest.raises(HandoverStateError):
        open_turn(_carried(FULL), "other")
