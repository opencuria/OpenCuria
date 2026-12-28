"""Tests for the copy of what a user sees."""

import base64
import threading

import pytest

from live_update.api import RefusedError
from live_update.screen import Chat, Screen, Streamed, Terminal, parts_of
from live_update.tools import wait_for


def test_pieces_and_copies_make_one_text_in_any_order():
    text = Streamed()

    assert text.piece(6, "world") == ""
    assert text.text == ""
    assert text.piece(0, "hello ") == ""
    assert text.text == "hello world"
    assert text.piece(8, "rld!") == ""
    assert text.whole("hello") == ""
    assert text.whole("hello world! And more") == ""
    assert text.text == "hello world! And more"


def test_a_copy_that_holds_several_early_pieces_takes_them_all():
    text = Streamed()
    text.piece(4, "two ")
    text.piece(8, "three ")
    text.piece(14, "four")
    assert text.whole("one two three ") == ""
    assert (text.text, text.early) == ("one two three four", {})


def test_many_early_pieces_wait_for_the_first_one():
    text = Streamed()
    for start in range(1, 2000):
        text.piece(start, "x")
    assert text.piece(0, "x") == ""
    assert (text.text, text.early) == ("x" * 2000, {})


def test_a_copy_fills_what_was_lost_on_the_way():
    text = Streamed("one ")
    text.piece(8, "three")

    assert text.whole("one two ") == ""
    assert text.text == "one two three"


def test_what_contradicts_is_a_finding():
    text = Streamed("hello")

    assert "'world' at 0 instead of 'hello'" in text.piece(0, "world")
    assert "instead of 'hello'" in text.whole("help")
    assert text.text == "hello"


def timeline(*parts, status="busy"):
    return {
        "session": {"status": status},
        "messages": [
            {"role": "user", "parts": []},
            {"role": "assistant", "parts": parts},
        ],
    }


def part(name, kind, *, state="completed", output=""):
    return {"id": name, "type": kind, "state": state, "output": output}


def test_a_chat_shows_the_server_and_what_came_since():
    chat = Chat()
    stored = timeline(
        part("t", "text", state="running", output="one "), part("c", "tool")
    )

    assert chat.show(stored) == []
    assert (
        chat.update({"part_id": "t", "delta": {"text": "two"}, "text_offset": 4}) == ""
    )
    assert chat.update({"part_id": "d", "delta": {"tool_started": "bash"}}) == ""
    assert chat.states == {"t": "running", "c": "completed", "d": "running"}
    assert chat.update({"part_id": "d", "delta": {"tool_error": "bash"}}) == ""
    assert chat.update({"delta": {"compaction": True}}) == ""

    assert chat.texts["t"].text == "one two"
    assert (chat.states["d"], chat.status) == ("error", "busy")
    assert len(chat.seen_at) == 4
    assert [p["id"] for p in parts_of(stored)] == ["t", "c"]


def test_what_an_event_told_since_is_newer_than_the_copy_asked_for_before():
    chat = Chat()
    chat.update({"part_id": "old", "delta": {"tool_started": "bash"}})
    chat.turn("busy")
    asked_at = len(chat.seen_at)
    chat.update({"part_id": "new", "delta": {"tool_completed": "bash"}})
    chat.turn("idle")

    copy = timeline(part("old", "tool"), part("new", "tool", state="running"))
    assert chat.show(copy, asked_at) == []

    assert chat.states == {"old": "completed", "new": "completed"}
    assert chat.status == "idle"
    assert chat.show(copy, len(chat.seen_at)) == []
    assert (chat.states["new"], chat.status) == ("running", "busy")


def test_a_piece_without_its_place_is_a_finding():
    piece = {"part_id": "t", "delta": {"text": "two"}}

    assert Chat().update(piece) == "a piece of text without its place"


def test_a_terminal_skips_what_it_has_and_knows_what_it_lacks():
    shell = Terminal("t", 10)

    assert shell.print(10, b"one")
    assert shell.print(12, b"e two")
    assert not shell.print(30, b"later")
    assert (shell.output, shell.position) == (b"one two", 17)


class Quiet(Screen):
    """A screen whose connection only remembers what is sent."""

    def __init__(self, api):
        super().__init__(api, "w")
        self.sent = []

        def emit(event, data, answered=None):
            self.sent.append((event, data))
            if answered is not None:
                self.answers.append(answered)
            return True

        self.connection.emit = emit
        #: What the server calls once it has handled an event.
        self.answers = []


@pytest.fixture
def screen(api):
    return Quiet(api)


def output(position, text, terminal="t"):
    data = base64.b64encode(text.encode()).decode()
    return {"terminal_id": terminal, "position": position, "data": data}


def test_events_of_chats_fill_the_screen(screen):
    piece = {
        "session_id": "s",
        "part_id": "p",
        "text_offset": 0,
        "delta": {"text": "a"},
    }
    screen._event("harness.part_updated", piece)
    screen._event("harness.part_updated", {**piece, "delta": {"text": "b"}})
    screen._event("harness.session_status", {"session_id": "s", "status": "idle"})
    asked = {"session_id": "s", "request_id": "r", "tool": "write"}
    screen._event("harness.permission_required", asked)
    decided = {"session_id": "s", "request_id": "r", "decision": "allow"}
    screen._event("harness.permission_required", decided)

    question = {"session_id": "q", "request_id": "q1", "status": "pending"}
    screen._event("harness.question_required", question)
    answered = {"session_id": "q", "request_id": "q0", "status": "answered"}
    screen._event("harness.question_required", answered)

    assert screen.chats["s"].status == "idle"
    assert screen.requests == {"s": asked, "q": question}
    assert screen.problems == ["s: 'b' at 0 instead of 'a'"]


def test_a_new_connection_reads_the_chats_again_and_goes_on_with_the_terminal(
    screen, web
):
    path = "/api/v1/harness/sessions/s/timeline"
    web.answers["GET", path] = [(200, timeline(part("p", "text", output="whole")))]
    screen.chats["s"] = Chat()
    screen.terminal = Terminal("t", 5)

    screen._connected()
    assert web.asked == []
    screen.answers[0]()
    wait_for("the chat", lambda: "p" in screen.chats["s"].texts, 10)

    assert screen.chats["s"].texts["p"].text == "whole"
    subscribed, attached = screen.sent
    assert subscribed == ("frontend:subscribe_workspace", {"workspace_id": "w"})
    assert attached[1] == {"workspace_id": "w", "terminal_id": "t", "position": 5}


def test_chats_are_read_without_their_events_and_again_with_them(screen, monkeypatch):
    subscribed, read = threading.Event(), []
    monkeypatch.setattr("live_update.screen._PATIENCE", (0.01, 60))

    def reload():
        read.append(subscribed.is_set())
        subscribed.set()

    monkeypatch.setattr(screen, "_reload", reload)
    screen._catch_up(subscribed)

    assert read == [False, True]


def test_a_chat_that_ends_while_it_is_read_is_over(screen, monkeypatch):
    ended = {"session_id": "s", "status": "idle"}

    def get(_path):
        screen._event("harness.session_status", ended)
        return timeline()

    monkeypatch.setattr(screen.api, "get", get)

    screen.reload("s")

    assert screen.chats["s"].status == "idle"


def test_a_chat_that_cannot_be_read_is_a_finding(screen, web):
    web.answers["GET", "/api/v1/harness/sessions/s/timeline"] = [(404, {})]
    screen.chats["s"] = Chat()

    screen._reload()

    assert "The chat s could not be read" in screen.problems[0]
    with pytest.raises(RefusedError):
        screen.reload("s")


def test_a_terminal_is_opened_and_its_output_kept_whole(screen, web):
    web.answers["POST", "/api/v1/workspaces/w/terminal/"] = [(202, {"task_id": "k"})]
    screen._event(
        "terminal:started", {"task_id": "k", "terminal_id": "t", "position": 0}
    )

    shell = screen.open_terminal()
    screen.type("ls\n")
    screen._event("terminal:output", output(0, "one "))
    screen._event("terminal:output", output(0, "foreign", terminal="other"))
    screen._event("terminal:output", output(8, "three"))
    screen._event("terminal:output", output(4, "two three"))

    assert shell.output == b"one two three"
    names = [
        (name.partition(":")[2], data.get("position")) for name, data in screen.sent
    ]
    assert names == [
        ("terminal_attach", 0),
        ("terminal_input", None),
        ("terminal_attach", 4),
    ]


def test_lost_output_and_a_closed_shell_are_told(screen):
    screen.terminal = Terminal("t", 0)
    screen._event("terminal:attached", {"terminal_id": "t", "position": 7})
    screen._event("terminal:closed", {"terminal_id": "t", "reason": "idle"})
    screen._attach()

    assert screen.problems == ["The terminal goes on at 7, not 0"]
    assert screen.terminal.closed == "idle"
    assert screen.sent == []


def test_a_terminal_that_is_not_possible_now_is_asked_for_again(screen, monkeypatch):
    waits = []

    class Timer:
        def __init__(self, seconds, action):
            waits.append(seconds)
            self.start = action

    monkeypatch.setattr("live_update.screen.threading.Timer", Timer)
    screen.terminal = Terminal("t", 3)

    screen._event("terminal:error", {"terminal_id": "t", "error": "The runner is away"})

    assert waits == [1]
    assert screen.sent[0][1]["position"] == 3
