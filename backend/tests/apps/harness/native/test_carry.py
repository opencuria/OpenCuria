"""Tests for the state of a native turn between two workers."""

from __future__ import annotations

import json
from typing import Any

import jsonschema
import pytest
from django.conf import settings

from apps.harness.agents.definitions import get_agent
from apps.harness.contracts.engine import RunOptions
from apps.harness.contracts.handover import HANDOVER_FINISH, HandoverStateError
from apps.harness.json_types import JsonObject
from apps.harness.native.carry import pause_turn, resume_turn
from apps.harness.native.turn import NativeTurn, RoundCall, Totals
from apps.harness.providers.base import LLMMessage, ToolSchema, Usage
from apps.harness.tools.base import SubtaskLink
from apps.harness.tools.invocation import PendingToolCall
from apps.harness.tools.skill import SkillCatalog
from apps.plugins.services.runtime_snapshot import SkillEntry
from tests.apps.harness.support.helpers import TERSE, queued_message

CONTRACT = settings.BASE_DIR.parent / "contracts/handover/run.schema.json"


def _turn(tools: tuple[str, ...] = ("bash",), skills: tuple[str, ...] = ()) -> Any:
    entries = [
        SkillEntry(name, name, "plugin", "what it does", "body") for name in skills
    ]
    return NativeTurn(
        agent=get_agent("build"),
        model="m",
        mode="build",
        opts=RunOptions(skill_catalog=SkillCatalog(entries) if entries else None),
        schemas=[ToolSchema(name, "") for name in tools],
    )


def _paused() -> Any:
    """Return a turn in the middle of a round, with something of everything."""
    turn = _turn()
    turn.step = 3
    turn.opening = False
    turn.totals = Totals(Usage(1, 2, 3, 0.1), Usage(10, 20, 30, 0.5))
    turn.messages = [
        LLMMessage("system", "be kind"),
        LLMMessage("user", [{"type": "text", "text": "hi"}], message_id="m-1"),
        LLMMessage("user", "not opened yet", skill_context="Be brief."),
        LLMMessage("assistant", None, tool_calls=[{"id": "a", "type": "function"}]),
    ]
    done = PendingToolCall("a", "bash", {"command": "ls"}, started=True)
    waiting = PendingToolCall(
        "b",
        "task",
        {"prompt": "go"},
        raw_arguments='{"prompt": "go"}',
        approved=True,
        started=True,
        subtask=SubtaskLink("s", "c", "m", "general", resumed=True),
    )
    turn.round = [
        RoundCall(done, LLMMessage("tool", "ok", tool_call_id="a")),
        RoundCall(waiting),
    ]
    turn.recent_calls = ["bash:{}"]
    turn.opts.once_approved = {("bash", "ls"), ("read", "a.png")}
    turn.arrived = [queued_message("more", TERSE)]
    turn.compaction_due = True
    turn.refused_reads = {"b.png"}
    turn.notice = "Earlier notice"
    return turn


def _carried(turn: Any) -> Any:
    """Return the state of *turn* as the next worker reads it."""
    result = pause_turn(turn)
    assert result.finish_reason == HANDOVER_FINISH
    assert result.output == ""
    return json.loads(json.dumps(result.handover))


def test_a_turn_goes_on_exactly_where_it_paused():
    before, after = _paused(), _turn()
    resume_turn(after, _carried(before))
    for name in (
        "step",
        "opening",
        "messages",
        "totals",
        "round",
        "recent_calls",
        "arrived",
        "compaction_due",
        "refused_reads",
        "notice",
    ):
        assert getattr(after, name) == getattr(before, name), name
    assert after.opts.once_approved == before.opts.once_approved
    assert _carried(after) == _carried(before)


def test_the_contract_describes_the_state():
    """Every key a release writes is declared there."""
    schema = json.loads(CONTRACT.read_text())
    for definition in schema["$defs"].values():
        definition.setdefault("additionalProperties", False)
    validator = jsonschema.Draft202012Validator(
        {"$ref": "#/$defs/NativeState", "$defs": schema["$defs"]}
    )
    validator.validate(_carried(_paused()))
    validator.validate(_carried(_turn()))


def test_a_state_of_another_release_is_read():
    """It may lack what this one knows and hold what only a later one does."""
    turn = _turn()
    least: JsonObject = {
        "step": 1,
        "messages": [{"role": "user"}],
        "usage": {},
        "last_step": {},
    }
    call: JsonObject = {
        "call_id": "a",
        "name": "bash",
        "arguments": {},
        "mood": "fine",
    }
    resume_turn(turn, {**least, "round": [{"call": call}], "tools": ["bash"], "x": 1})
    assert turn.messages == [LLMMessage("user")]
    assert turn.round == [RoundCall(PendingToolCall("a", "bash", {}))]
    assert (turn.opening, turn.notice) == (False, "")


@pytest.mark.parametrize("state", [{}, {"step": "many"}, {"step": 1, "messages": {}}])
def test_a_state_that_cannot_be_read_is_refused_without_quoting_it(state):
    with pytest.raises(HandoverStateError) as refusal:
        resume_turn(_turn(), state)
    assert refusal.value.__cause__ is None


def test_the_model_learns_what_changed_on_the_way():
    before = _turn(tools=("bash", "gone"), skills=("old", "kept"))
    before.notice = "Earlier notice"
    after = _turn(tools=("bash", "fresh"), skills=("kept", "new"))
    resume_turn(after, _carried(before))
    earlier, change = after.notice.split("\n\n", 1)
    assert earlier == "Earlier notice"
    for name in ("gone", "fresh", "old", "new"):
        assert name in change
    assert "kept" not in change
    assert "bash" not in change


def test_nothing_changed_means_nothing_is_said():
    turn = _turn()
    resume_turn(turn, _carried(_turn()))
    assert turn.notice == ""
