"""The main agent's calls that were put off because the turn was to leave.

The CLI keeps the first of them open in its transcript and carries it out first
when it resumes, under its old id. It refuses the others; the model asks for them
again, under new ids. Both times the chat goes on with the call it already shows.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from typing import Any

#: How often in a row one call may be put off before the pause counts as failed.
MAX_DEFERRALS = 8
#: What the model words anew each time without meaning another call.
_REMARKS = frozenset({"description"})


def call_identity(wire: str, arguments: dict[str, Any]) -> str:
    """Return a bounded value that is the same for the same call only."""
    meant = {key: value for key, value in arguments.items() if key not in _REMARKS}
    text = json.dumps([wire, meant], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


@dataclass(frozen=True)
class DeferredCall:
    """One call that was put off and how far the chat had followed it."""

    #: The id the CLI knows the call by.
    id: str
    #: The id of its first attempt, which the chat knows it by.
    public_id: str
    #: Tool name as the CLI sends it.
    wire: str
    identity: str
    #: Tool name and step of the call's events.
    tool: str
    step: int
    #: The chat shows the call.
    queued: bool = False
    #: The user was asked to allow the call.
    asked: bool = False
    #: The call was announced as running; it waits for the user's answers.
    started: bool = False
    #: Times the call was put off since a worker took it up last. A call that waits
    #: for its user was taken up; it may move as often as updates come.
    deferrals: int = 1


class DeferredCalls:
    """Finds the call the CLI or the model comes back with."""

    def __init__(self, calls: Iterable[DeferredCall] = ()) -> None:
        self._calls = list(calls)
        #: Messages of the main agent since a call was put off last.
        self._messages = 0
        #: Calls of the open message; those behind them are others.
        self._fresh: set[str] = set()

    def __iter__(self) -> Iterator[DeferredCall]:
        """Iterate over the calls that did not come back yet."""
        return iter(tuple(self._calls))

    def __len__(self) -> int:
        """Return how many calls did not come back yet."""
        return len(self._calls)

    def add(self, call: DeferredCall) -> None:
        """Remember a call that is put off now."""
        self._calls.append(call)
        self._fresh.add(call.public_id)
        self._messages = 0

    def take(self, call_id: str) -> DeferredCall | None:
        """Remove and return the call with the CLI's id *call_id*."""
        call = next((item for item in self._calls if item.id == call_id), None)
        if call is not None:
            self._calls.remove(call)
        return call

    def find(self, call_id: str, wire: str, identity: str) -> DeferredCall | None:
        """Return the call that comes back as *call_id*, now under that id.

        What the user was asked about is only ever the very same call. Any other
        one may come back with new arguments: nobody has seen its old ones.
        """
        same = self._earlier(wire)
        call = next(
            (item for item in self._calls if item.id == call_id),
            next(
                (item for item in same if item.identity == identity),
                next((item for item in same if not (item.asked or item.started)), None),
            ),
        )
        return replace(call, id=call_id) if call is not None else None

    def remove(self, call: DeferredCall) -> None:
        """Forget a call that came back."""
        self._calls = [item for item in self._calls if item.public_id != call.public_id]

    def expects(self, wire: str) -> bool:
        """Return whether the chat shows a call that *wire* may come back as."""
        return any(item.queued for item in self._earlier(wire))

    def _earlier(self, wire: str) -> list[DeferredCall]:
        """Return the calls of a tool that an earlier message made."""
        return [
            item
            for item in self._calls
            if item.wire == wire and item.public_id not in self._fresh
        ]

    def message_began(self) -> list[DeferredCall]:
        """Remove and return the calls the model passed over in its last message."""
        self._messages += 1
        self._fresh.clear()
        if self._messages < 2:
            return []
        passed = [item for item in self._calls if not (item.asked or item.started)]
        self._calls = [item for item in self._calls if item.asked or item.started]
        return passed

    def drain(self) -> list[DeferredCall]:
        """Remove and return every call."""
        calls, self._calls = self._calls, []
        return calls
