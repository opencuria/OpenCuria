"""What a running Codex turn does right now, read from its notifications."""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from .events import has_failed, presentation
from .protocol import Message

#: Items during which the model speaks.
_SPEECH = frozenset({"agentMessage", "reasoning"})
#: Items that report something and take no time.
_REMARKS = frozenset({"userMessage", "hookPrompt", "plan", "subAgentActivity"})
#: How many ended subagents a turn remembers, and of how many actions the result.
_MAX_ENDED = 256
#: How much it remembers of an action's arguments and of a result.
_MAX_ARGUMENTS = 500
_MAX_RESULT = 4000

#: The round of an action that belongs to a subagent.
_ELSEWHERE = -1


@dataclass(frozen=True)
class EndedAction:
    """An action of the root thread, with the rounds it began and ended in."""

    id: str
    title: str
    failed: bool
    result: str
    began: int
    ended: int


@dataclass(frozen=True)
class EndedAgent:
    """A subagent and the round of the root thread it ended in."""

    name: str
    thread: str
    answer: str
    ended: int


class TurnActivity:
    """Follows the root thread of one turn and the subagents it started.

    A round is one response of the model with the calls it makes. It is over
    when the outputs of these calls are recorded in the thread.
    """

    def __init__(
        self,
        thread: str,
        turn: str,
        *,
        agents: Callable[[], Mapping[str, Mapping[str, Any]]],
        is_managed: Callable[[Message], bool],
    ) -> None:
        """Follow *turn* of the root *thread*.

        *agents* returns what is known of the subagents by their thread;
        *is_managed* tells which calls OpenCuria carries out itself.
        """
        self.thread, self._turn = thread, turn
        self._agents, self._is_managed = agents, is_managed
        #: How many rounds are over.
        self.rounds = 0
        #: The open calls that OpenCuria carries out itself, what Codex carries
        #: out and what the model says, each with the round it began in.
        self.managed: dict[str, int] = {}
        self._actions: dict[str, int] = {}
        self._speech: dict[str, int] = {}
        self._answers: dict[str, str] = {}
        self._known_ended: set[str] = set()
        #: None is ever left out: whoever goes on with the turn must know them all.
        self.ended_actions: list[EndedAction] = []
        self.ended_agents: deque[EndedAgent] = deque(maxlen=_MAX_ENDED)

    @property
    def background(self) -> bool:
        """Whether something runs that outlasts its round and dies with Codex."""
        return any(began < self.rounds for began in self._actions.values()) or any(
            not agent["finished"] for agent in self._agents().values()
        )

    @property
    def quiet(self) -> bool:
        """Whether Codex carries out nothing and the model does not speak."""
        return not self._actions and self.rounds not in self._speech.values()

    def observe(self, method: str, params: Message) -> None:
        """Follow one notification that was projected already."""
        thread = str(params.get("threadId") or "")
        item: Message = params.get("item") or {}
        if thread == self.thread:
            if params.get("turnId") != self._turn:
                return
            if method == "thread/tokenUsage/updated":
                self.rounds += 1
            else:
                self._observe_item(method, item, self.rounds)
        elif item.get("type") not in _SPEECH:
            self._observe_item(method, item, _ELSEWHERE)
        elif method == "item/completed" and item["type"] == "agentMessage":
            self._answers[thread] = str(item.get("text") or "")[:_MAX_RESULT]
        self._observe_agents()

    def _observe_agents(self) -> None:
        for thread, agent in self._agents().items():
            if not agent["finished"]:
                self._known_ended.discard(thread)
            elif thread not in self._known_ended:
                self._known_ended.add(thread)
                name = str(agent["description"])[:_MAX_ARGUMENTS]
                answer = self._answers.pop(thread, "")
                self.ended_agents.append(EndedAgent(name, thread, answer, self.rounds))

    def _observe_item(self, method: str, item: Message, round_: int) -> None:
        key, kind = str(item.get("id") or ""), item.get("type")
        if not key or kind in _REMARKS:
            return
        if kind in _SPEECH:
            opened = self._speech
        else:
            opened = self.managed if self._is_managed(item) else self._actions
        if method == "item/started":
            opened.setdefault(key, round_)
        elif method == "item/completed":
            began = opened.pop(key, round_)
            if kind not in _SPEECH and round_ != _ELSEWHERE:
                self._end(key, item, began)

    def _end(self, key: str, item: Message, began: int) -> None:
        tool, title, arguments, output = presentation(item)
        if tool != "bash":
            title += " " + json.dumps(arguments, ensure_ascii=False)[:_MAX_ARGUMENTS]
        self.ended_actions.append(
            EndedAction(
                key, title, has_failed(item), output[:_MAX_RESULT], began, self.rounds
            )
        )
        if len(self.ended_actions) > _MAX_ENDED:
            old = self.ended_actions[-_MAX_ENDED - 1]
            self.ended_actions[-_MAX_ENDED - 1] = replace(old, result="[cut]")
