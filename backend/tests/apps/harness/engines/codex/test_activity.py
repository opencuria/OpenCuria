"""What a running Codex turn does, read from the notifications of 0.179.0."""

from __future__ import annotations

from typing import Any

from apps.harness.engines.codex.activity import EndedAgent, TurnActivity

ROOT, TURN = "root", "turn"


class _Turn:
    """Reports items like the app-server does."""

    def __init__(self) -> None:
        self.agents: dict[str, dict[str, Any]] = {}
        self.activity = TurnActivity(
            ROOT,
            TURN,
            agents=lambda: self.agents,
            is_managed=lambda item: item["type"] == "dynamicToolCall",
        )

    def item(
        self, phase: str, kind: str, key: str, thread: str = ROOT, **fields: Any
    ) -> None:
        self.activity.observe(
            f"item/{phase}",
            {
                "threadId": thread,
                "turnId": TURN,
                "item": {"type": kind, "id": key, **fields},
            },
        )

    def command(self, phase: str, key: str, thread: str = ROOT, **fields: Any) -> None:
        self.item(
            phase,
            "commandExecution",
            key,
            thread,
            **{"command": f"run {key}", "status": "completed", **fields},
        )

    def end_round(self, thread: str = ROOT, turn: str = TURN) -> None:
        self.activity.observe(
            "thread/tokenUsage/updated", {"threadId": thread, "turnId": turn}
        )


def test_a_command_keeps_the_turn_busy_until_it_ends():
    turn = _Turn()
    activity = turn.activity
    assert activity.quiet
    turn.command("started", "a")
    turn.command("started", "b")
    turn.command("completed", "a", aggregatedOutput="fine", exitCode=0)
    assert not activity.quiet
    turn.command("completed", "b", aggregatedOutput="bad", exitCode=1, status="failed")
    turn.end_round()
    assert activity.quiet
    assert activity.rounds == 1
    ended = [
        (x.id, x.title, x.failed, x.began, x.ended) for x in activity.ended_actions
    ]
    assert ended == [("a", "$ run a", False, 0, 0), ("b", "$ run b", True, 0, 0)]
    assert "fine" in activity.ended_actions[0].result


def test_no_command_is_forgotten_however_many_there_are():
    """Old results go; what was called must be known or it may be called again."""
    turn = _Turn()
    for number in range(300):
        turn.command("completed", f"c{number}", aggregatedOutput="fine", exitCode=0)
    ended = turn.activity.ended_actions
    assert [action.title for action in ended] == [f"$ run c{n}" for n in range(300)]
    assert ended[43].result == "[cut]"
    assert "fine" in ended[44].result


def test_a_command_that_outlasts_its_round_runs_in_the_background():
    turn = _Turn()
    turn.command("started", "server")
    assert not turn.activity.background
    turn.end_round()
    assert turn.activity.background
    turn.command("completed", "server")
    assert not turn.activity.background
    assert turn.activity.ended_actions[0].began < turn.activity.ended_actions[0].ended


def test_the_model_is_quiet_once_it_said_what_it_had_to_say():
    turn = _Turn()
    turn.item("started", "reasoning", "r")
    assert not turn.activity.quiet
    turn.item("completed", "reasoning", "r")
    turn.item("started", "agentMessage", "m", text="")
    assert not turn.activity.quiet
    # Its end can be missing; the next round begins without it.
    turn.end_round()
    assert turn.activity.quiet
    assert not turn.activity.background


def test_calls_of_opencuria_are_open_but_no_action_of_codex():
    turn = _Turn()
    turn.item("started", "dynamicToolCall", "q", tool="question", arguments={})
    assert turn.activity.quiet
    assert turn.activity.managed == {"q": 0}
    turn.item("completed", "dynamicToolCall", "q", tool="question", arguments={"a": 1})
    assert turn.activity.managed == {}
    assert '"arguments": {"a": 1}' in turn.activity.ended_actions[0].title


def test_items_that_take_no_time_and_other_turns_do_not_count():
    turn = _Turn()
    for kind in ("userMessage", "hookPrompt", "plan", "subAgentActivity"):
        turn.item("started", kind, kind)
    turn.item("started", "commandExecution", "")
    turn.end_round(turn="earlier")
    turn.activity.observe("thread/status/changed", {"threadId": ROOT})
    assert turn.activity.quiet
    assert turn.activity.rounds == 0


def test_a_subagent_is_background_work_until_it_ends():
    turn = _Turn()
    turn.agents["child"] = {"finished": False, "description": "Helper"}
    assert turn.activity.background
    turn.command("started", "c", thread="child")
    assert not turn.activity.quiet
    turn.item("started", "agentMessage", "m", thread="child", text="")
    turn.command("completed", "c", thread="child")
    assert turn.activity.quiet, "what a subagent says does not matter"
    assert not turn.activity.ended_actions, "its calls are not the root's"
    turn.item("completed", "agentMessage", "m", thread="child", text="The answer.")
    turn.end_round()
    turn.agents["child"]["finished"] = True
    turn.end_round(thread="child")
    assert not turn.activity.background
    assert turn.activity.rounds == 1
    ended = EndedAgent("Helper", "child", "The answer.", 1)
    assert list(turn.activity.ended_agents) == [ended]


def test_a_subagent_that_is_asked_again_ends_again():
    turn = _Turn()
    turn.agents["child"] = {"finished": True, "description": "Helper"}
    turn.end_round()
    turn.agents["child"]["finished"] = False
    turn.end_round()
    assert turn.activity.background
    turn.agents["child"]["finished"] = True
    turn.end_round()
    assert [agent.ended for agent in turn.activity.ended_agents] == [1, 3]
