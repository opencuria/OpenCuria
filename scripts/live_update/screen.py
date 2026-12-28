"""What a user sees who has every chat and a terminal open the whole time.

The copy is kept the way the apps keep theirs: pieces of text say where they start, a
new connection reads the chats again, and a terminal goes on from the byte it needs.
Everything that does not fit together is a finding.
"""

from __future__ import annotations

import base64
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import cast

from live_update.api import Api, Json
from live_update.realtime import Realtime
from live_update.tools import CheckError, expect, wait_for

#: The parts whose text the timeline holds.
_SPOKEN = "text"
#: What stands for the chat itself among the names of its parts.
_CHAT = ""
#: Seconds the apps wait for the events of a workspace before they read its chats, and
#: how long they still read them again when the events come.
_PATIENCE = (5, 60)


@dataclass
class Streamed:
    """A text that arrives in pieces and as whole copies, in any order."""

    text: str = ""
    #: Pieces whose beginning is still missing, by where they start.
    early: dict[int, str] = field(default_factory=dict[int, str])

    def piece(self, start: int, text: str) -> str:
        """Add a piece; returns what does not fit to the text, normally nothing."""
        self.early[start] = text
        return self._catch_up()

    def whole(self, text: str) -> str:
        """Take over a copy of the server; returns what contradicts it."""
        shorter, longer = sorted((self.text, text), key=len)
        if not longer.startswith(shorter):
            return f"{text[-80:]!r} instead of {self.text[-80:]!r}"
        self.text = longer
        return self._catch_up()

    def _catch_up(self) -> str:
        """Add the pieces whose beginning is there; returns what does not fit."""
        problems: list[str] = []
        while self.early and (start := min(self.early)) <= len(self.text):
            text = self.early.pop(start)
            known = self.text[start : start + len(text)]
            if known == text[: len(known)]:
                self.text += text[len(known) :]
            else:
                problems.append(f"{text!r} at {start} instead of {known!r}")
        return "; ".join(problems)


@dataclass
class Chat:
    """What is on the screen of one chat."""

    texts: dict[str, Streamed] = field(default_factory=dict[str, Streamed])
    #: The state of every part.
    states: dict[str, str] = field(default_factory=dict[str, str])
    status: str = ""
    #: When something new appeared.
    seen_at: list[float] = field(default_factory=list[float])
    #: Which event told a state last, by its place in ``seen_at``.
    _told: dict[str, int] = field(default_factory=dict[str, int])

    def show(
        self, timeline: Mapping[str, object], asked_at: int | None = None
    ) -> list[str]:
        """Take over what the server has; returns what contradicts the screen.

        ``asked_at`` is the length of ``seen_at`` when the server was asked: states
        told by later events are newer than this copy.
        """

        def is_news(name: str) -> bool:
            return asked_at is None or self._told.get(name, 0) <= asked_at

        problems: list[str] = []
        session = cast("Json", timeline["session"])
        if is_news(_CHAT):
            self.status = str(session["status"])
        for part in parts_of(timeline):
            name = str(part["id"])
            if is_news(name):
                self.states[name] = str(part["state"])
            if part["type"] == _SPOKEN:
                text = self.texts.setdefault(name, Streamed())
                problems.append(text.whole(str(part["output"])))
        return [problem for problem in problems if problem]

    def update(self, event: Mapping[str, object]) -> str:
        """Take over a change of a part; returns what does not fit."""
        name = str(event.get("part_id") or "")
        delta = cast("Json", event.get("delta") or {})
        self.seen_at.append(time.time())
        if not name:
            return ""
        if _SPOKEN in delta:
            text = self.texts.setdefault(name, Streamed())
            start = event.get("text_offset")
            if start is None:
                return "a piece of text without its place"
            return text.piece(int(cast("int", start)), str(delta[_SPOKEN]))
        for key, state in _ENDS.items():
            if key in delta:
                self.states[name], self._told[name] = state, len(self.seen_at)
        return ""

    def turn(self, status: str) -> None:
        """Take over that the chat works or does not any more."""
        self.seen_at.append(time.time())
        self.status, self._told[_CHAT] = status, len(self.seen_at)


_ENDS = {
    "tool_started": "running",
    "tool_completed": "completed",
    "tool_error": "error",
}


def parts_of(timeline: Mapping[str, object]) -> list[Json]:
    """Return the parts of all messages of a timeline."""
    messages = cast("list[Json]", timeline["messages"])
    return [part for m in messages for part in cast("list[Json]", m["parts"])]


class Terminal:
    """A shell and everything it printed."""

    def __init__(self, terminal_id: str, position: int) -> None:
        self.id = terminal_id
        self.output = b""
        #: Where the output begins that this screen has.
        self._began = position
        self.closed = ""
        #: Seconds between two pieces of output, the longest first.
        self.pauses: list[float] = []
        self._last = time.time()

    @property
    def position(self) -> int:
        """The next byte the screen needs."""
        return self._began + len(self.output)

    def print(self, start: int, data: bytes) -> bool:
        """Add output; False when bytes before it are missing."""
        if start > self.position:
            return False
        fresh = data[self.position - start :]
        if fresh:
            now = time.time()
            self.pauses.append(now - self._last)
            self.output, self._last = self.output + fresh, now
        return True


class Screen:
    """All chats and terminals of a workspace, as a browser shows them."""

    def __init__(self, api: Api, workspace: str) -> None:
        self.api, self.workspace = api, workspace
        self.chats: dict[str, Chat] = {}
        self.terminal: Terminal | None = None
        #: What did not fit together.
        self.problems: list[str] = []
        #: The requests of agents that wait for the user, by session.
        self.requests: dict[str, Json] = {}
        self._started: dict[str, Json] = {}
        self._lock = threading.RLock()
        self.connection = Realtime(api, self._event, self._connected)

    def open(self) -> None:
        """Connect and stay connected."""
        self.connection.open()

    def close(self) -> None:
        """Close the browser."""
        self.connection.close()

    def _connected(self) -> None:
        """Subscribe, go on with the terminal and read the chats again."""
        subscribed = threading.Event()
        self.connection.emit(
            "frontend:subscribe_workspace",
            {"workspace_id": self.workspace},
            subscribed.set,
        )
        self._attach()
        threading.Thread(target=self._catch_up, args=(subscribed,), daemon=True).start()

    def _catch_up(self, subscribed: threading.Event) -> None:
        """Read the chats once their events come, and before when that takes long."""
        for patience in _PATIENCE:
            events_come = subscribed.wait(patience)
            self._reload()
            if events_come:
                return

    def _reload(self) -> None:
        for session in list(self.chats):
            try:
                self.reload(session)
            except CheckError as problem:
                self.problems.append(f"The chat {session} could not be read: {problem}")

    def reload(self, session: str) -> Json:
        """Read a chat from the server and return it."""
        with self._lock:
            chat = self.chats.setdefault(session, Chat())
            asked_at = len(chat.seen_at)
        timeline = self.api.get(f"/harness/sessions/{session}/timeline")
        with self._lock:
            self._note(session, *chat.show(timeline, asked_at))
        return timeline

    def _note(self, session: str, *problems: str) -> None:
        self.problems += [f"{session}: {problem}" for problem in problems if problem]

    def _event(self, name: str, data: Json) -> None:
        with self._lock:
            session = str(data.get("session_id") or "")
            if name == "harness.part_updated":
                chat = self.chats.setdefault(session, Chat())
                self._note(session, chat.update(data))
            elif name == "harness.session_status":
                self.chats.setdefault(session, Chat()).turn(str(data["status"]))
            elif name in {"harness.permission_required", "harness.question_required"}:
                if (
                    "decision" not in data
                    and data.get("status", "pending") == "pending"
                ):
                    self.requests[session] = data
            elif name.startswith("terminal:"):
                self._shell(name, data)

    # -- the terminal ------------------------------------------------------------

    def open_terminal(self) -> Terminal:
        """Start a shell in the workspace and return it."""
        task = str(self.api.post(f"/workspaces/{self.workspace}/terminal/")["task_id"])
        event = wait_for("a shell", lambda: self._started.get(task), 60)
        with self._lock:
            position = int(cast("int", event["position"]))
            self.terminal = Terminal(str(event["terminal_id"]), position)
        self._attach()
        return self.terminal

    def type(self, text: str) -> None:
        """Type into the terminal."""
        shell = self.terminal
        expect(shell, "an open terminal")
        self.connection.emit("frontend:terminal_input", self._of_shell(text=text))

    def _of_shell(self, *, text: str = "", position: int | None = None) -> Json:
        shell = cast("Terminal", self.terminal)
        event: Json = {"workspace_id": self.workspace, "terminal_id": shell.id}
        if text:
            event["data"] = base64.b64encode(text.encode()).decode()
        if position is not None:
            event["position"] = position
        return event

    def _attach(self) -> None:
        if self.terminal is not None and not self.terminal.closed:
            self.connection.emit(
                "frontend:terminal_attach",
                self._of_shell(position=self.terminal.position),
            )

    def _shell(self, name: str, data: Json) -> None:
        if name == "terminal:started":
            self._started[str(data["task_id"])] = data
        shell = self.terminal
        if shell is None or data.get("terminal_id") != shell.id:
            return
        if name == "terminal:output":
            content = base64.b64decode(str(data["data"]))
            if not shell.print(int(cast("int", data["position"])), content):
                self._attach()
        elif name == "terminal:attached":
            if int(cast("int", data["position"])) > shell.position:
                self.problems.append(
                    f"The terminal goes on at {data['position']}, not {shell.position}"
                )
        elif name == "terminal:closed":
            shell.closed = str(data.get("reason") or "closed")
        elif name == "terminal:error":
            # Not possible at the moment: the app asks again a little later.
            timer = threading.Timer(1, self._attach)
            timer.daemon = True
            timer.start()
