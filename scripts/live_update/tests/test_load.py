"""Tests for the load: what it starts, and what it finds wrong afterwards."""

import json
from types import SimpleNamespace
from typing import cast

import pytest

from live_update.api import Json, Try
from live_update.guest import EFFECTS
from live_update.load import (
    Chatter,
    Load,
    Traffic,
    Turn,
    once,
    pauses,
    said,
    wrong_calls,
    wrong_words,
)
from live_update.machine import Guest
from live_update.model.script import Call, Script, Step
from live_update.screen import Chat, Terminal
from live_update.tools import CheckError
from live_update.user import ENGINES, User

EFFECT = Script("one", (Step(calls=(Call("effect", "one"),)), Step()))
DONE = ["begin", "end"]


def timeline(
    script, *, heard=(), finish="stop", error="", status="idle", state="completed"
) -> Json:
    """Return what the server holds of a turn that did all of *script*."""
    parts: list[Json] = []

    def part(kind, **fields):
        name = f"{script.name}-{len(parts)}"
        parts.append(
            {"id": name, "type": kind, "state": "completed", "output": "", **fields}
        )

    for number, step in enumerate(script.steps):
        part("text", output=" ".join(script.says(number)))
        for _ in step.calls:
            part("tool", state=state)
    part("text", output=" ".join([*(f"heard-{word}" for word in heard), script.end]))
    answer: Json = {
        "role": "assistant",
        "finish": finish,
        "error": error,
        "parts": parts,
    }
    question: Json = {"role": "user", "parts": []}
    return {"session": {"status": status}, "messages": [question, answer]}


class FakeUser(User):
    """An installation in which every turn is over as soon as it is asked for."""

    def __init__(self, api):
        super().__init__(api)
        self.workspace = "w"
        self.timelines, self.runs, self.done = {}, [], []

    def chat(self, engine, script, *, mode="build", key=""):
        session = f"s{len(self.timelines)}"
        self.timelines[session] = timeline(script)
        self.done.append((engine, mode, script.name))
        return session

    def timeline(self, session):
        return self.timelines[session]

    def schedule(self, engine, script):
        return "task"

    def stop_schedule(self, task):
        self.done.append("stopped")

    def occurrences(self, task):
        return self.runs

    def steer(self, session, word):
        self.done.append(("steer", session, word))

    def abort(self, session):
        self.done.append(("abort", session))

    def allow(self, session, request):
        self.done.append(("allow", session, request))

    def answer(self, session, request, words):
        self.done.append(("answer", session, request, words))


class FakeGuest(Guest):
    """A guest whose file of effects the test writes."""

    def __init__(self):
        super().__init__("w")
        self.effects, self.commands = {}, []

    def run(self, command, *, fails=False):
        self.commands.append(command)
        if command != f"cat {EFFECTS}":
            return ""
        lines = [
            f"{what} {name} 1" for name, seen in self.effects.items() for what in seen
        ]
        return "\n".join(lines)


@pytest.fixture
def load(api):
    """Return a load of which everything went well."""
    user, guest = FakeUser(api), FakeGuest()
    load = Load(user, guest, "x", full=False)
    session = user.chat("native", EFFECT)
    load.turns["one"] = Turn(session, EFFECT, "native")
    guest.effects["one"] = DONE
    load.chatter.session = user.chat("native", load.chatter._next())
    guest.effects["x-chat-0-0"] = DONE
    for name, seen in user.timelines.items():
        load.screen.chats[name] = Chat()
        assert load.screen.chats[name].show(seen) == []
    load.terminal = Terminal("t", 0)
    assert load.terminal.print(0, b"n=0; while\r\nline 1 of 7\r\nline 2 of 7\r\nroot# ")
    return load


def test_nothing_is_wrong_when_all_went_well(load):
    assert load.problems() == []


def test_a_command_that_ran_twice_is_found(load):
    load.guest.effects["one"] = [*DONE, *DONE]

    assert load.problems() == [f"one: the command one did {DONE + DONE}"]


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"finish": "aborted"}, "ended as"),
        ({"error": "lost"}, "ended as"),
        ({"state": "running"}, "1 calls are shown as"),
        ({"heard": ["hint"]}, "words missing"),
    ],
)
def test_a_turn_that_ended_otherwise_is_found(load, change, expected):
    other = timeline(EFFECT, **change)
    load.user.timelines["s0"] = other
    load.screen.chats["s0"] = Chat()
    load.screen.chats["s0"].show(other)

    (problem,) = load.problems()
    assert problem.startswith(f"one: {expected}")


def test_a_message_into_the_turn_is_heard_once(load):
    load.turns["one"].heard.append("hint")

    assert load.problems() == ["one: heard-hint came 0 times"]


def test_a_turn_the_user_stopped_ends_as_stopped(load):
    load.turns["one"].aborted = True
    assert load.problems() == ["one: ended as [('stop', '')]"]

    stopped = timeline(EFFECT, finish="aborted")
    load.user.timelines["s0"] = stopped
    assert load.problems() == []


def test_the_screen_has_to_show_what_the_server_holds(load):
    chat = load.screen.chats["s0"]
    chat.texts["one-0"].text += " more"
    chat.states["one-1"] = "running"
    chat.states["gone"] = "completed"

    text, call, only = load.problems()
    assert "the screen shows 'one.0.0 one.0.1 one.0.2 more', not" in text
    assert call == "one: the screen shows a call as running"
    assert only == "one: only the screen has gone"


def test_a_chat_that_never_appeared_is_found(load):
    del load.screen.chats["s0"]

    assert load.problems() == ["one: was never on the screen"]


def test_a_message_that_was_answered_twice_is_found(load):
    script = load.chatter.scripts[0]
    once_more = cast("list[Json]", timeline(script)["messages"])
    twice = {**timeline(script), "messages": [*once_more, *once_more]}
    load.user.timelines[load.chatter.session] = twice

    found = "\n".join(load.problems())
    assert "x-chat: the answers are" in found
    assert "x-chat: 1 calls are shown as ['completed', 'completed']" in found


def occurrence(minute, status="skipped", reason="task_already_active"):
    due = f"2026-01-01T12:{minute:02}:00Z"
    return {"status": status, "reason": reason, "scheduled_for": due}


def test_a_scheduled_task_is_due_every_minute_and_runs_once(load):
    load._task = "task"
    first = occurrence(0, "succeeded", "")
    load.user.runs = [occurrence(2), occurrence(1), first]
    assert load.problems() == []

    load.user.runs = [occurrence(3), occurrence(1, "error"), first]
    assert load.problems() == [
        "scheduled: ended as ['error', 'succeeded']",
        "scheduled: a minute is missing or came twice: ['12:00', '12:01', '12:03']",
    ]
    load.user.runs = [occurrence(1, reason="missed_occurrence"), first, first]
    assert load.problems() == [
        "scheduled: ended as ['succeeded', 'succeeded']",
        "scheduled: left out because of {'missed_occurrence'}",
        "scheduled: a minute is missing or came twice: ['12:00', '12:00', '12:01']",
    ]


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        (b"line 1 of 7\r\nline 3 of 7\r\n", "lines are missing or doubled: [1, 3]"),
        (b"line 1 of 7\r\nline 1 of 7\r\n", "lines are missing or doubled: [1, 1]"),
        (b"line 1 of 7\r\nline 2 of 8\r\n", "another shell answers"),
    ],
)
def test_the_lines_of_the_terminal_have_to_fit(load, output, expected):
    load.terminal = Terminal("t", 0)
    load.terminal.print(0, output)

    assert load.problems() == [expected]


def test_a_request_may_fail_only_where_something_crashed(load):
    load.traffic.api.tries += [
        Try(1.0, "GET", "/", 0.1, 200),
        Try(2.0, "GET", "/", 0.1, 401),
        Try(3.0, "GET", "/", 0.5, 502),
        Try(4.0, "GET", "/", 0.0, 0, "ConnectionRefusedError"),
    ]

    assert load.problems() == [
        "request: 3.0 /: 502 after 0.5 s",
        "request: 4.0 /: ConnectionRefusedError after 0.0 s",
    ]
    assert load.problems(crashed=True) == []


def test_everything_runs_before_the_load_is_open(api, monkeypatch):
    user, guest = FakeUser(api), FakeGuest()
    load = Load(user, guest, "x")
    monkeypatch.setattr(load.screen, "open", lambda: None)
    talking = []
    monkeypatch.setattr(Chatter, "open", lambda self: talking.append(self.name))
    monkeypatch.setattr(load.traffic, "open", lambda: None)
    shell = Terminal("t", 0)
    monkeypatch.setattr(load.screen, "open_terminal", lambda: shell)
    monkeypatch.setattr(load.screen, "type", lambda _: shell.print(0, b"line 5 of 7"))
    running = [f"x-long-{engine}" for engine in ENGINES]
    running += ["x-child", "x-aborted", "x-scheduled"]
    guest.effects = {name: ["begin"] for name in running}
    chats = ["x-chat", *(f"x-steady-{engine}" for engine in ENGINES)]
    guest.effects |= {f"{name}-0-0": DONE for name in chats}
    user.runs = [{"session_id": "s-scheduled"}]
    for number, name in ((4, "permission"), (5, "question")):
        load.screen.requests[f"s{number}"] = {"request_id": name}

    load.open()

    started = {name: turn.engine for name, turn in load.turns.items()}
    assert set(started) == {
        *(f"long-{engine}" for engine in ENGINES),
        *("parent", "permission", "question", "aborted", "scheduled"),
    }
    assert ("native", "plan", "x-permission") in user.done
    for _, do in load.deeds():
        do()
    assert talking == chats
    assert ("allow", "s4", "permission") in user.done
    assert ("answer", "s5", "question", "Yes") in user.done
    assert ("steer", "s2", "x-hint-codex") in user.done
    assert load.turns["long-codex"].heard == ["x-hint-codex"]
    assert load.turns["aborted"].aborted


def test_a_run_that_ends_before_the_load_is_open_is_named(load, clock, monkeypatch):
    monkeypatch.setattr("live_update.load._BEGIN", 0)
    for part in (load.screen, load.chatter, load.traffic):
        monkeypatch.setattr(part, "open", lambda: None)
    monkeypatch.setattr(load, "_shell", lambda: None)
    load.user.timelines["s0"] = timeline(EFFECT, finish="error", error="no stream")

    with pytest.raises(CheckError, match=r"ended: \{'one': \['no stream'\]"):
        load.open()


def test_the_end_lets_the_commands_go_and_waits(load, monkeypatch):
    load._task = "task"
    load.user.runs = [{"finished_at": "12:00"}]
    monkeypatch.setattr(load.chatter, "close", lambda: None)

    load.close()

    assert load.guest.commands == ["touch /workspace/go-x"]
    assert "stopped" in load.user.done


def test_a_turn_that_never_ends_is_named_with_its_last_words(load, clock, monkeypatch):
    monkeypatch.setattr("live_update.load._END", 0)
    monkeypatch.setattr(load.chatter, "close", lambda: None)
    load.user.timelines["s0"] = timeline(EFFECT, status="busy")

    with pytest.raises(CheckError, match=r"the end of one\n.*busy.*one.end"):
        load.close()


def test_a_light_load_is_one_run_of_each_engine(api, monkeypatch):
    user, guest = FakeUser(api), FakeGuest()
    load = Load(user, guest, "x", full=False)
    for part in (load.screen, load.chatter, load.traffic):
        monkeypatch.setattr(part, "open", lambda: None)
    monkeypatch.setattr(load, "_shell", lambda: None)
    names = [f"x-long-{engine}" for engine in ENGINES]
    guest.effects = {name: ["begin"] for name in [*names, "x-chat-0-0"]}

    load.open()

    assert [name for _, _, name in user.done] == names
    assert len(load.turns["long-codex"].script.steps) == 1


@pytest.mark.parametrize("late", ["x-long-codex", "x-chat-0-0"])
def test_the_load_is_open_once_every_agent_is_at_work(load, clock, monkeypatch, late):
    monkeypatch.setattr("live_update.load._BEGIN", 0)
    for part in (load.screen, load.chatter, load.traffic):
        monkeypatch.setattr(part, "open", lambda: None)
    monkeypatch.setattr(load, "_shell", lambda: None)
    names = [*(f"x-long-{engine}" for engine in ENGINES), "x-chat-0-0"]
    load.guest.effects = {name: ["begin"] for name in names if name != late}

    with pytest.raises(CheckError, match="every long command running in the guest"):
        load.open()
    load.guest.effects[late] = ["begin"]
    load.open()


def test_a_run_has_time_to_move_after_its_long_command(api):
    script = Load(FakeUser(api), FakeGuest(), "x")._lasting("long-codex")

    first, *rest = script.steps
    assert first.calls[0].path == "/workspace/go-x"
    assert sum(step.words * step.pause for step in rest) >= 30
    assert all(step.calls for step in rest)


def test_the_traffic_asks_until_it_is_closed(web, api, clock):
    web.answers["GET", "/one"] = [(200, {}), (500, {})]
    traffic = Traffic(api, ("/one",))

    traffic.open()
    while len(api.tries) < 3:
        pass
    traffic.close()

    count = len(api.tries)
    assert traffic.failures()[0].split()[1:3] == ["/one:", "500"]
    assert len(web.asked) == count


def test_the_chatter_writes_the_next_message_when_the_last_is_answered(load, clock):
    chatter = load.chatter
    chatter.scripts.clear()

    def answered(session, script, key):
        sent.append(key)
        whole = "".join(one.text for one in chatter.scripts)
        load.screen.chats[session] = Chat(status="idle")
        load.screen.chats[session].texts["t"] = SimpleNamespace(text=whole)
        if len(sent) == 3:
            chatter._over.set()

    sent = []
    load.user.chat = lambda _, script: answered("s", script, "first") or "s"
    load.user.say = answered
    chatter.open()
    chatter._thread.join()

    assert [script.name for script in chatter.scripts] == [
        f"x-chat-{number}" for number in range(3)
    ]
    assert len(set(sent)) == 3
    assert chatter.problems == []


def test_a_talkative_chat_has_a_command_after_every_few_words(load):
    chatter = Chatter(load.user, load.screen, "x-steady-codex", "codex", 3)

    script = chatter._next()

    assert [len(step.calls) for step in script.steps] == [1, 1, 1]
    assert script.steps[2].calls[0].key == "x-steady-codex-0-2"
    assert chatter._next().name == "x-steady-codex-1"


def test_words_calls_and_commands_have_to_be_there_once():
    text = said(timeline(EFFECT, heard=["hint"]))

    assert wrong_words(EFFECT, ["hint"], text) == []
    assert wrong_calls(EFFECT, timeline(EFFECT)) == []
    assert once("one", {"one": DONE}) == []
    (problem,) = wrong_words(EFFECT, ["hint"], text.replace("one.0.1 ", ""))
    assert problem.startswith("words missing: ['one.0.1'], too many: []")
    (problem,) = wrong_words(EFFECT, ["hint"], f"{text} one.end")
    assert "too many: ['one.end', 'one.end']" in problem
    assert once("two", {}) == ["the command two did []"]


def test_the_longest_pause_counts_from_the_update_on():
    chat = Chat(seen_at=[1.0, 90.0, 100.0, 103.0, 110.0, 111.0])

    assert pauses(chat, 95.0) == 7.0
    assert pauses(Chat(), 0) > 1000


def test_scripts_are_plain_json():
    assert json.loads(EFFECT.prompt.partition("SCRIPT ")[2].removesuffix(" END"))
