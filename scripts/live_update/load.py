"""The load of the test: everything a user can have running when an update comes.

It is put on an installation, lives through whatever happens to that, and then says
what does not match: what the user saw, what the server holds and what happened in the
guest all have to be exactly what the stand-in model was told to do.
"""

from __future__ import annotations

import http.client
import re
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from itertools import pairwise
from typing import cast

from live_update import guest
from live_update.api import Api, Json
from live_update.machine import Guest
from live_update.model.script import Call, Script, Step
from live_update.screen import Chat, Screen, Terminal, parts_of
from live_update.tools import wait_for
from live_update.user import ENGINES, Engine, User, answers_of

#: How many short commands a turn of a talkative chat has.
_STEPS = 10
#: Seconds everything may take to begin, and to end once the update is through; and
#: those until a chat has its answer: a dozen agents share the two processors of a guest.
_BEGIN, _END, _ANSWER = 600, 420, 900

#: The turns that wait for the user.
_ASKING = {"permission", "question"}
_MINUTE = timedelta(minutes=1)
_LINE = re.compile(rb"line (\d+) of (\d+)\r?\n")


@dataclass
class Turn:
    """A run of an agent and how it is to end."""

    session: str
    script: Script
    engine: Engine
    #: The words the user sent into it.
    heard: list[str] = field(default_factory=list[str])
    aborted: bool = False


@dataclass
class Traffic:
    """A steady stream of requests, each sent once: no answer is a finding."""

    api: Api
    paths: tuple[str, ...]
    _over: threading.Event = field(default_factory=threading.Event)
    _threads: list[threading.Thread] = field(default_factory=list[threading.Thread])

    def open(self) -> None:
        """Start asking, each path by a thread of its own."""
        for path in self.paths:
            thread = threading.Thread(target=self._ask, args=[path], daemon=True)
            self._threads.append(thread)
            thread.start()

    def _ask(self, path: str) -> None:
        while not self._over.wait(0.2):
            try:
                status, _ = self.api.once("GET", path)
                if status == 401:
                    self.api.get("/auth/me/")  # gets a new token
            except (OSError, http.client.HTTPException):
                continue  # noted with the attempts

    def close(self) -> None:
        """Stop asking."""
        self._over.set()
        for thread in self._threads:
            thread.join()

    def failures(self) -> list[str]:
        """Return the requests that were not answered as they should be."""
        return [
            f"{one.at:.1f} {one.path}: {one.status or one.error} after {one.seconds:.1f} s"
            for one in self.api.tries
            if one.status != 200 and one.status != 401
        ]


class Chatter:
    """Somebody who writes one message after the other and gets every one answered.

    An answer has *steps*, each with a few words and a short command.
    """

    def __init__(
        self,
        user: User,
        screen: Screen,
        name: str,
        engine: Engine = "native",
        steps: int = 1,
    ) -> None:
        self._user, self._screen, self.name = user, screen, name
        self._engine: Engine = engine
        self._steps = steps
        self.scripts: list[Script] = []
        self.session = ""
        self.problems: list[str] = []
        self._over = threading.Event()
        self._thread = threading.Thread(target=self._talk, daemon=True)

    def _next(self) -> Script:
        key = f"{self.name}-{len(self.scripts)}"
        steps = tuple(
            Step(words=4, pause=0.3, calls=(Call("effect", f"{key}-{number}"),))
            for number in range(self._steps)
        )
        self.scripts.append(Script(key, steps))
        return self.scripts[-1]

    def open(self) -> None:
        """Send the first message and go on by itself."""
        self.session = self._user.chat(self._engine, self._next())
        self._thread.start()

    def _talk(self) -> None:
        try:
            self._answered()
            while not self._over.wait(0.5):
                # The key says that a message that arrives twice is the same.
                self._user.say(self.session, self._next(), str(uuid.uuid4()))
                self._answered()
        except AssertionError as problem:
            self.problems.append(str(problem))

    def _answered(self) -> None:
        end = f"{self.scripts[-1].end} "

        def look() -> bool:
            chat = self._screen.chats.get(self.session)
            return chat is not None and chat.status == "idle" and end in spoken(chat)

        wait_for(f"the answer {end}", look, _ANSWER, every=0.1)

    def stop(self) -> None:
        """Write nothing more after the message that waits for its answer."""
        self._over.set()

    def close(self) -> None:
        """Wait for the last answer and stop."""
        self.stop()
        self._thread.join()


def spoken(chat: Chat) -> str:
    """Return every text on the screen of a chat, in the order it appeared."""
    return "".join(text.text for text in chat.texts.values())


class Load:
    """Everything that runs, by name."""

    def __init__(
        self, user: User, machine: Guest, name: str, *, full: bool = True
    ) -> None:
        self.user, self.guest, self.name = user, machine, name
        #: Without it there are only a long run of each engine, a chat and the terminal.
        self._full = full
        #: The commands that wait end once this file exists.
        self._go = f"/workspace/go-{name}"
        self.screen = Screen(user.api, user.workspace)
        self.turns: dict[str, Turn] = {}
        self.traffic = Traffic(
            Api(user.api.host, user.api.port, user.api.account),
            ("/", "/api/v1/version/", "/api/v1/harness/conversations/"),
        )
        self.chatter = Chatter(user, self.screen, f"{name}-chat")
        #: The chats in which an agent of each engine talks and works all the time.
        self.steady: dict[Engine, Chatter] = {
            one: Chatter(user, self.screen, f"{name}-steady-{one}", one, _STEPS)
            for one in (ENGINES if full else ())
        }
        #: The scheduled task that is due every minute.
        self._task = ""
        self.terminal: Terminal | None = None

    @property
    def _chatters(self) -> list[Chatter]:
        return [self.chatter, *self.steady.values()]

    # -- the beginning -------------------------------------------------------------

    def open(self) -> None:
        """Start everything and wait until it is in full swing."""
        self.screen.open()
        if self._full:
            self._schedule()
        waiting = [f"{self.name}-long-{engine}" for engine in ENGINES]
        for engine in ENGINES:
            self._long(engine)
        if self._full:
            self._subagent()
            self._asking()
            self._long("native", "aborted")
            waiting += [f"{self.name}-child", f"{self.name}-aborted"]
        for chatter in self._chatters:
            chatter.open()
        self._shell()
        self.traffic.open()
        talking = {f"{chatter.name}-0-0" for chatter in self._chatters}

        def busy() -> bool:
            effects = self.effects()
            lasting = all(effects.get(key) == ["begin"] for key in waiting)
            return lasting and talking <= effects.keys()

        wait_for(
            "every long command running in the guest, and every chat",
            busy,
            _BEGIN,
            seen=self._so_far,
            every=2,
        )
        for name in _ASKING & self.turns.keys():
            wait_for(
                f"the {name} an agent asks for", lambda n=name: self._request(n), 60
            )

    def _so_far(self) -> str:
        """Return what runs, and how the runs ended that should not have ended."""
        ended = {
            name: [answer["error"] for answer in answers_of(timeline)]
            for name, turn in self.turns.items()
            if over(timeline := self.user.timeline(turn.session))
        }
        return f"{self.effects()}, ended: {ended}"

    def _start(
        self, name: str, engine: Engine, script: Script, mode: str = "build"
    ) -> None:
        session = self.user.chat(engine, script, mode=mode)
        self.turns[name] = Turn(session, script, engine)

    def _lasting(self, name: str) -> Script:
        """Return a script whose command lasts until the update is through.

        In the full load it has more to do then, and takes its time for that: there a
        worker that was replaced lets it go, for which it needs a few commands itself.
        """
        key = f"{self.name}-{name}"
        steps = [Step(calls=(Call("effect", key, self._go),))]
        steps += [
            Step(words=20, pause=0.5, calls=(Call("effect", f"{key}-then-{number}"),))
            for number in range(3 if self._full else 0)
        ]
        return Script(key, tuple(steps))

    def _long(self, engine: Engine, name: str = "") -> None:
        name = name or f"long-{engine}"
        self._start(name, engine, self._lasting(name))

    def _subagent(self) -> None:
        """Start a run whose subagent has the long command."""
        child = Script(
            f"{self.name}-subagent",
            (Step(calls=(Call("effect", f"{self.name}-child", self._go),)), Step()),
        )
        task = Call("task", f"{self.name}-task", prompt=child.prompt)
        parent = Script(f"{self.name}-parent", (Step(calls=(task,)), Step()))
        self._start("parent", "native", parent)

    def _asking(self) -> None:
        """Start a run that waits for a permission, and one that waits for an answer."""
        path = f"/workspace/{self.name}-written.md"
        write = Call("write", f"{self.name}-write", path)
        question = Call("question", f"{self.name}-question")
        for name, call, mode in (
            ("permission", write, "plan"),
            ("question", question, "build"),
        ):
            script = Script(f"{self.name}-{name}", (Step(calls=(call,)), Step()))
            self._start(name, "native", script, mode)

    def _schedule(self) -> None:
        """Let a task be due every minute: it begins, and then it is still at it.

        It is the first of all because it begins only where nobody else works.
        """
        script = self._lasting("scheduled")
        self._task = self.user.schedule("native", script)
        wait_for(
            "the scheduled run",
            lambda: self.effects().get(script.name) == ["begin"],
            _BEGIN,
            seen=self._occurrences,
        )
        session = next(run["session_id"] for run in self._occurrences())
        self.turns["scheduled"] = Turn(str(session), script, "native")

    def _shell(self) -> None:
        self.terminal = self.screen.open_terminal()
        loop = (
            f"n=0; while [ ! -e {self._go} ]; do n=$((n+1)); "
            'echo "line $n of $$"; sleep 0.1; done\n'
        )
        self.screen.type(loop)
        shell = self.terminal
        wait_for("lines in the terminal", lambda: b"line 5 of" in shell.output, 60)

    # -- what the user does meanwhile ----------------------------------------------

    def _request(self, name: str) -> str:
        request = self.screen.requests.get(self.turns[name].session)
        return str(request["request_id"]) if request else ""

    def deeds(self) -> list[tuple[str, Callable[[], None]]]:
        """Return what the user still wants to do, in any order and at any time."""
        turns = self.turns

        def allow() -> None:
            turn = turns["permission"]
            self.user.allow(turn.session, self._request("permission"))

        def answer() -> None:
            turn = turns["question"]
            self.user.answer(turn.session, self._request("question"), "Yes")

        def steer(engine: Engine) -> None:
            turn, word = turns[f"long-{engine}"], f"{self.name}-hint-{engine}"
            self.user.steer(turn.session, word)
            turn.heard.append(word)

        def abort() -> None:
            turns["aborted"].aborted = True
            self.user.abort(turns["aborted"].session)

        steers = [(f"steers {one}", partial(steer, one)) for one in ENGINES]
        return [("allows", allow), ("answers", answer), ("aborts", abort), *steers]

    # -- the end -------------------------------------------------------------------

    def effects(self) -> dict[str, list[str]]:
        """Return the commands that began and ended in the guest."""
        return guest.effects(self.guest.run(f"cat {guest.EFFECTS}", fails=True))

    def close(self) -> None:
        """Let the long commands end and wait until everything is done."""
        if self._task:
            self.user.stop_schedule(self._task)
        self.guest.run(f"touch {self._go}")
        for chatter in self._chatters:
            chatter.stop()
        for chatter in self._chatters:
            chatter.close()
        for name, turn in self.turns.items():
            self._ended(name, turn)
        wait_for(
            "the end of the scheduled runs",
            lambda: all(run["finished_at"] for run in self._occurrences()),
            _END,
            seen=self._occurrences,
        )
        self.traffic.close()

    def _ended(self, name: str, turn: Turn) -> None:
        def look() -> bool:
            return over(self.user.timeline(turn.session))

        def seen() -> str:
            timeline = self.user.timeline(turn.session)
            return f"{timeline['session']}: {said(timeline)[-300:]}"

        wait_for(f"the end of {name}", look, _END, seen=seen, every=1)

    def _occurrences(self) -> list[Json]:
        return self.user.occurrences(self._task) if self._task else []

    # -- what has to be true ---------------------------------------------------------

    def problems(self, *, crashed: bool = False) -> list[str]:
        """Return everything that is not exactly as it was meant to be.

        Where something *crashed* a request may fail; nothing else may.
        """
        found = [f"on the screen: {problem}" for problem in self.screen.problems]
        for chatter in self._chatters:
            found += [f"writing: {problem}" for problem in chatter.problems]
        if not crashed:
            refused = self.screen.connection.failures
            found += [f"request: {failure}" for failure in self.traffic.failures()]
            found += [f"realtime: {failure}" for failure in refused]
        effects = self.effects()
        for name, turn in self.turns.items():
            found += [f"{name}: {problem}" for problem in self._wrong(turn, effects)]
        for chatter in self._chatters:
            found += self._chat(chatter, effects)
        found += self._schedules()
        found += self._lines()
        return found

    def _wrong(self, turn: Turn, effects: dict[str, list[str]]) -> list[str]:
        timeline = self.user.timeline(turn.session)
        found = self._differences(turn.session, timeline)
        answers = answers_of(timeline)
        ends = [(str(one["finish"]), str(one["error"])) for one in answers]
        if turn.aborted:
            found += [] if ends[-1][0] == "aborted" else [f"ended as {ends}"]
            return found
        if any(error or finish in {"aborted", "error"} for finish, error in ends):
            found.append(f"ended as {ends}")
        found += wrong_words(turn.script, turn.heard, said(timeline))
        found += wrong_calls(turn.script, timeline)
        for step in turn.script.steps:
            for call in step.calls:
                if call.kind == "effect":
                    found += once(call.key, effects)
        return found

    def _differences(self, session: str, timeline: Json) -> list[str]:
        """Compare the screen with what somebody sees who opens the chat now."""
        chat = self.screen.chats.get(session)
        if chat is None:
            return ["was never on the screen"]
        found: list[str] = []
        stored = {str(part["id"]): part for part in parts_of(timeline)}
        for name, part in stored.items():
            shown = chat.texts[name].text if name in chat.texts else ""
            if part["type"] == "text" and shown != part["output"]:
                found.append(
                    f"the screen shows {shown[-80:]!r}, not {part['output']!r}"
                )
            if part["type"] == "tool" and chat.states.get(name) != part["state"]:
                found.append(f"the screen shows a call as {chat.states.get(name)}")
        found += [f"only the screen has {n}" for n in chat.states if n not in stored]
        return found

    def _chat(self, chatter: Chatter, effects: dict[str, list[str]]) -> list[str]:
        """Check that every message arrived once and was answered once."""
        timeline = self.user.timeline(chatter.session)
        found = self._differences(chatter.session, timeline)
        whole = "".join(script.text for script in chatter.scripts)
        if said(timeline).split() != whole.split():
            found.append(f"the answers are {said(timeline)!r}, not {whole!r}")
        steps = tuple(step for script in chatter.scripts for step in script.steps)
        found += wrong_calls(Script(chatter.name, steps), timeline)
        for call in (call for step in steps for call in step.calls):
            found += once(call.key, effects)
        return [f"{chatter.name}: {problem}" for problem in found]

    def _schedules(self) -> list[str]:
        """Check that the task was due every minute, and that one run did it."""
        runs = self._occurrences()
        ends = [run["status"] for run in runs if run["status"] != "skipped"]
        found = [f"ended as {ends}"] if self._task and ends != ["succeeded"] else []
        reasons = {str(run["reason"]) for run in runs if run["status"] == "skipped"}
        if others := reasons - {"task_already_active"}:
            found.append(f"left out because of {others}")
        due = sorted(datetime.fromisoformat(str(run["scheduled_for"])) for run in runs)
        if any(after - before != _MINUTE for before, after in pairwise(due)):
            times = [f"{one:%H:%M}" for one in due]
            found.append(f"a minute is missing or came twice: {times}")
        return [f"scheduled: {problem}" for problem in found]

    def _lines(self) -> list[str]:
        """Check the output of the shell: every line once, all by one process."""
        shell = cast("Terminal", self.terminal)
        lines = [(int(n), process) for n, process in _LINE.findall(shell.output)]
        found = [f"the terminal closed: {shell.closed}"] if shell.closed else []
        if [number for number, _ in lines] != list(range(1, len(lines) + 1)):
            found.append(f"lines are missing or doubled: {[n for n, _ in lines]}")
        if len({process for _, process in lines}) != 1:
            found.append("another shell answers")
        return found


def over(timeline: Json) -> bool:
    """Return whether nothing runs in a chat."""
    return cast("Json", timeline["session"])["status"] == "idle"


def said(timeline: Json) -> str:
    """Return everything the agent said in a chat."""
    parts = [
        part
        for message in answers_of(timeline)
        for part in cast("list[Json]", message["parts"])
    ]
    return "".join(f"{part['output']} " for part in parts if part["type"] == "text")


def wrong_words(script: Script, heard: list[str], text: str) -> list[str]:
    """Compare what the agent said with what it was to say, word by word."""
    answers = [f"heard-{word}" for word in heard]
    words = text.split()
    found = [f"{a} came {words.count(a)} times" for a in answers if words.count(a) != 1]
    rest = [word for word in words if word not in answers]
    expected = script.text.split()
    if rest != expected:
        missing = [word for word in expected if word not in rest]
        more = [word for word in rest if word not in expected or rest.count(word) > 1]
        found.append(
            f"words missing: {missing[:5]}, too many: {more[:5]} in {text[-400:]}"
        )
    return found


def wrong_calls(script: Script, timeline: Json) -> list[str]:
    """Return the calls that are not shown as done exactly once."""
    calls = [part for part in parts_of(timeline) if part["type"] == "tool"]
    states = sorted(str(part["state"]) for part in calls)
    wanted = sum(len(step.calls) for step in script.steps)
    if states == ["completed"] * wanted:
        return []
    return [f"{wanted} calls are shown as {states}"]


def once(key: str, effects: dict[str, list[str]]) -> list[str]:
    """Return what is wrong with a command that has to happen exactly once."""
    seen = effects.get(key, [])
    return [] if seen == ["begin", "end"] else [f"the command {key} did {seen}"]


def pauses(chat: Chat, since: float) -> float:
    """Return the longest time nothing new appeared in a chat, in seconds."""
    seen = [at for at in chat.seen_at if at >= since]
    gaps = [after - before for before, after in pairwise(seen)]
    return max(gaps, default=time.time() - since)
