"""What a prompt asks the stand-in model to say and to do."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass, field
from typing import Literal, cast

Kind = Literal["effect", "question", "write", "task"]

#: A message that a user sends into a running turn; the model says that it heard it.
STEER = re.compile(r"\bSTEER ([\w-]+)")
_HEARD = re.compile(r"\bheard-([\w-]+)")
#: What a command says when it is through (``guest.py``).
_DID = re.compile(r"\bdid ([\w.-]+)")
_SCRIPT = re.compile(r'SCRIPT (?=\{")')
#: What follows a script that is complete.
_END = " END"
#: So often a call without a result is made; then something is wrong.
_ATTEMPTS = 4


@dataclass(frozen=True)
class Call:
    """Something the model does, by a name that is used once."""

    kind: Kind
    key: str
    #: For an effect the file it waits for, for a write the file it creates.
    path: str = ""
    #: The prompt of the subagent of a task.
    prompt: str = ""


@dataclass(frozen=True)
class Step:
    """One answer of the model: words, then calls."""

    words: int = 3
    #: Seconds before each word.
    pause: float = 0.02
    calls: tuple[Call, ...] = ()


@dataclass(frozen=True)
class Script:
    """A turn of an agent, step by step."""

    name: str
    steps: tuple[Step, ...]

    @property
    def prompt(self) -> str:
        """The message of the user that makes the model do this."""
        return f"Please do {self.name}.\nSCRIPT {json.dumps(asdict(self))}{_END}"

    def says(self, step: int) -> list[str]:
        """Return the words of a step."""
        return [f"{self.name}.{step}.{word}" for word in range(self.steps[step].words)]

    @property
    def end(self) -> str:
        """The last word of the turn."""
        return f"{self.name}.end"

    @property
    def text(self) -> str:
        """Everything the model says, if nobody interrupts it."""
        spoken = [word for step in range(len(self.steps)) for word in self.says(step)]
        return "".join(f"{word} " for word in [*spoken, self.end])


def _script(value: dict[str, object]) -> Script:
    steps = cast("list[dict[str, object]]", value["steps"])
    return Script(
        str(value["name"]),
        tuple(
            Step(
                words=int(cast("int", step["words"])),
                pause=float(cast("float", step["pause"])),
                calls=tuple(
                    Call(
                        cast("Kind", call["kind"]),
                        call["key"],
                        call["path"],
                        call["prompt"],
                    )
                    for call in cast("list[dict[str, str]]", step["calls"])
                ),
            )
            for step in steps
        ),
    )


def find(text: str) -> Script | None:
    """Return the script a text of a user ends with; programs may wrap the text.

    One that asks for something aside, like a title, may cut it off: that is no script.
    """
    starts = [match.end() for match in _SCRIPT.finditer(text)]
    if not starts:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(text, starts[-1])
    except json.JSONDecodeError as broken:
        if _END in text[broken.pos :]:
            raise
        return None
    return _script(cast("dict[str, object]", value))


@dataclass(frozen=True)
class Answer:
    """What the model says and does now."""

    name: str
    words: list[str] = field(default_factory=list[str])
    pause: float = 0.0
    #: The calls to make, each with a new id.
    calls: list[tuple[str, Call]] = field(default_factory=list[tuple[str, Call]])


def key_of(call_id: str) -> str:
    """Return which call an id belongs to; programs may put something before it."""
    return call_id.rpartition("_")[0].rpartition("+")[2]


#: The seconds to wait before a part of a reply, and the part.
Piece = tuple[float, bytes]

#: To whoever asks without a script: a title, a summary, a program that warms up.
ASIDE = Answer("aside", ["A ", "title"])


@dataclass
class Progress:
    """How far a conversation has come with its script."""

    script: Script
    done: set[str] = field(default_factory=set[str])
    #: How often each call was made already.
    made: Counter[str] = field(default_factory=Counter[str])
    #: Everything the model said in this turn.
    said: str = ""
    #: What the user sent into the turn.
    steers: list[str] = field(default_factory=list[str])

    def finished(self, texts: Iterable[str]) -> None:
        """Note the commands that *texts* call finished."""
        for text in texts:
            self.done.update(_DID.findall(text))

    def _news(self) -> Iterator[str]:
        heard = Counter(_HEARD.findall(self.said))
        for steer in self.steers:
            if heard[steer]:
                heard[steer] -= 1
            else:
                yield f"heard-{steer}"

    def next(self) -> Answer:
        """Return what comes next: all up to the first call that is not done, or the end.

        An answer without a call is the last one of a turn.
        """
        script, words = self.script, list[str]()
        for number, step in enumerate(script.steps):
            spoken = [f"{word} " for word in script.says(number)]
            if spoken and spoken[0] not in self.said:
                words += spoken
            left = [call for call in step.calls if call.key not in self.done]
            if stuck := [call.key for call in left if self.made[call.key] >= _ATTEMPTS]:
                return Answer(script.name, [f"{script.name}.stuck-at-{stuck[0]} "])
            if left:
                calls = [(f"{call.key}_{self.made[call.key]}", call) for call in left]
                return Answer(script.name, words, step.pause, calls)
        words += [f"{word} " for word in self._news()]
        if f"{script.end} " not in self.said:
            words.append(f"{script.end} ")
        return Answer(script.name, words or ["again "], 0.02)
