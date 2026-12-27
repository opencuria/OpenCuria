"""Tests for the state of a Codex turn between two workers."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import jsonschema
import pytest
from django.conf import settings

from apps.harness.contracts.handover import HandoverStateError
from apps.harness.engines.codex.carry import (
    CodexState,
    PutOffCall,
    open_turn,
    pack_turn,
)
from apps.harness.providers.base import Usage
from tests.apps.harness.support.helpers import TERSE, queued_message

CONTRACT = settings.BASE_DIR.parent / "contracts/handover/run.schema.json"

LEAST = CodexState(thread="thread", note="Go on.", usage=Usage(1, 2, 3, 0.0))
FULL = replace(
    LEAST,
    output="So far.",
    put_off=[
        PutOffCall("a", "mcp_test_write", {"path": "x"}),
        PutOffCall("b", "question", {}, "Ask", asked=True, approved=True, started=True),
    ],
    unread=[queued_message("more", TERSE)],
    once_approved=[("edit", "x")],
    subagents={"child": {"finished": True, "description": "Helper"}},
)


def _carried(state: CodexState) -> Any:
    """Return *state* as the next worker reads it from the database."""
    return json.loads(json.dumps(pack_turn(state)))


@pytest.mark.parametrize("state", [LEAST, FULL])
def test_a_state_arrives_as_it_was(state):
    assert open_turn(_carried(state), "thread") == state


@pytest.mark.parametrize("state", [LEAST, FULL])
def test_the_contract_describes_the_state(state):
    """Every key a release writes is declared there."""
    schema = json.loads(CONTRACT.read_text())
    for definition in schema["$defs"].values():
        definition.setdefault("additionalProperties", False)
    jsonschema.Draft202012Validator(
        {"$ref": "#/$defs/CodexState", "$defs": schema["$defs"]}
    ).validate(_carried(state))


def test_a_state_of_another_release_is_read():
    """It may lack what this one knows and hold what only a later one does."""
    packed = _carried(replace(LEAST, put_off=[PutOffCall("a", "question", {})]))
    for key in ("output", "unread", "once_approved", "subagents"):
        del packed[key]
    for key in ("title", "asked", "approved", "started"):
        del packed["put_off"][0][key]
    packed["mood"] = packed["put_off"][0]["mood"] = "fine"
    assert open_turn(packed, "thread").put_off == [PutOffCall("a", "question", {})]


@pytest.mark.parametrize(
    "broken", [{"note": None}, {"put_off": [{}]}, {"usage": 3}, {"subagents": []}]
)
def test_a_state_that_cannot_be_read_is_refused_without_quoting_it(broken):
    with pytest.raises(HandoverStateError) as refusal:
        open_turn({**_carried(FULL), **broken}, "thread")
    assert refusal.value.__cause__ is None


def test_a_state_of_another_thread_is_refused():
    """The run's session was bound anew; the turn would go on in the wrong chat."""
    with pytest.raises(HandoverStateError):
        open_turn(_carried(FULL), "other")
