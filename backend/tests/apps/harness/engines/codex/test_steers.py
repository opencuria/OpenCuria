"""Messages of the user on their way into a running Codex turn."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import pytest

from apps.harness.contracts.handover import PauseGate, PauseLevel
from apps.harness.contracts.steering import SteerEntry, SteeringChannel
from apps.harness.engines.codex.protocol import CodexProtocolError, CodexRPCError
from apps.harness.engines.codex.steers import SteerFeed
from tests.apps.harness.support.helpers import queued_message


async def _to_input(entry: SteerEntry) -> list[dict[str, Any]]:
    return [{"type": "text", "text": entry.content}]


def _unread(feed: SteerFeed) -> list[str]:
    return [entry.content for entry in feed.unread()]


class _Codex:
    """Takes messages like the app-server does, one reply at a time."""

    def __init__(self, reply: Callable[[], object] = dict) -> None:
        self.sent: list[dict[str, Any]] = []
        self.arrived = asyncio.Event()
        self.answer = asyncio.Event()
        self._reply = reply

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        assert (method, params["threadId"], params["expectedTurnId"]) == (
            "turn/steer",
            "thread",
            "turn",
        )
        self.sent.append(params)
        self.arrived.set()
        await self.answer.wait()
        self._reply()
        return {}

    def read(self, index: int) -> dict[str, Any]:
        """Return the item that tells that the model read a message."""
        key = self.sent[index]["clientUserMessageId"]
        return {"item": {"type": "userMessage", "clientId": key}}


class _Chat:
    """The user's side: what was typed and what the chat shows as delivered."""

    def __init__(self) -> None:
        self.shown: list[str] = []
        self.channel = SteeringChannel(self._deliver)

    async def _deliver(self, entries: list[SteerEntry]) -> None:
        self.shown.extend(entry.content for entry in entries)

    def waiting(self) -> list[str]:
        return [entry.content for entry in self.channel.pending()]


def _refuse() -> None:
    raise CodexRPCError("turn/steer", -32600)


def _break() -> None:
    raise CodexProtocolError("gone")


def _working() -> PauseGate:
    gate = PauseGate()
    gate.begin()
    return gate


async def _left(gate: PauseGate) -> None:
    changed = asyncio.Event()
    gate.watch(changed.set)
    while not gate.leaving:
        await changed.wait()
        changed.clear()
        await asyncio.sleep(0)


async def test_a_message_is_shown_once_codex_has_it_and_unread_until_the_model_does():
    chat, codex, gate = _Chat(), _Codex(), _working()
    chat.channel.submit("be quick")
    feed = SteerFeed(gate, chat.channel, _to_input)
    feed.start(codex, "thread", "turn")
    await asyncio.wait_for(codex.arrived.wait(), 5)
    assert (chat.shown, chat.waiting()) == ([], ["be quick"])
    codex.answer.set()
    await feed.finish()
    assert (chat.shown, chat.waiting()) == (["be quick"], [])
    assert _unread(feed) == ["be quick"]
    feed.observe("item/started", {"item": {"type": "agentMessage", "id": "x"}})
    assert _unread(feed) == ["be quick"]
    feed.observe("item/started", codex.read(0))
    assert _unread(feed) == []


async def test_codex_gets_only_the_messages_of_the_runs_user():
    chat, codex = _Chat(), _Codex()
    chat.channel.user_id = 7
    codex.answer.set()
    chat.channel.submit("theirs", user_id=8)
    chat.channel.submit("mine", user_id=7)
    feed = SteerFeed(_working(), chat.channel, _to_input)
    feed.start(codex, "thread", "turn")
    await asyncio.wait_for(codex.arrived.wait(), 5)
    await asyncio.sleep(0.05)
    await feed.finish()
    assert (chat.shown, chat.waiting()) == (["mine"], ["theirs"])


async def test_a_message_codex_refuses_stays_queued():
    """The turn is over: what was typed too late begins the next one."""
    chat, codex = _Chat(), _Codex(_refuse)
    codex.answer.set()
    chat.channel.submit("too late")
    feed = SteerFeed(_working(), chat.channel, _to_input)
    feed.start(codex, "thread", "turn")
    await asyncio.wait_for(codex.arrived.wait(), 5)
    await feed.finish()
    assert (chat.shown, chat.waiting(), _unread(feed)) == ([], ["too late"], [])


async def test_a_turn_cannot_leave_while_a_message_is_on_its_way():
    chat, codex, gate = _Chat(), _Codex(), _working()
    chat.channel.submit("one")
    chat.channel.submit("two")
    feed = SteerFeed(gate, chat.channel, _to_input)
    feed.start(codex, "thread", "turn")
    await asyncio.wait_for(codex.arrived.wait(), 5)
    gate.request(PauseLevel.ALWAYS)
    gate.end()
    assert not gate.leaving
    codex.answer.set()
    await asyncio.wait_for(_left(gate), 5)
    await feed.finish()
    assert chat.shown == ["one"]
    assert chat.waiting() == ["two"], "it goes to the next worker with the queue"
    assert _unread(feed) == ["one"]


async def test_a_message_whose_acceptance_is_unknown_ends_the_turn():
    """It may be in the thread already, so it is never sent again."""
    chat, codex = _Chat(), _Codex(_break)
    codex.answer.set()
    chat.channel.submit("maybe")
    feed = SteerFeed(_working(), chat.channel, _to_input)
    feed.check()
    feed.start(codex, "thread", "turn")
    await asyncio.wait_for(codex.arrived.wait(), 5)
    await asyncio.sleep(0.05)
    with pytest.raises(CodexProtocolError):
        feed.check()
    with pytest.raises(CodexProtocolError):
        await feed.finish()
    assert (chat.shown, chat.waiting()) == ([], [])


async def test_a_message_that_was_not_sent_yet_is_given_back():
    chat, codex, gate = _Chat(), _Codex(), _working()
    prepares = asyncio.Event()

    async def slow_input(_entry: SteerEntry) -> list[dict[str, Any]]:
        prepares.set()
        await asyncio.Event().wait()
        return []

    chat.channel.submit("with a big file")
    feed = SteerFeed(gate, chat.channel, slow_input)
    feed.start(codex, "thread", "turn")
    await asyncio.wait_for(prepares.wait(), 5)
    await feed.finish()
    assert chat.waiting() == ["with a big file"]
    assert chat.channel.withdraw(chat.channel.pending()[0].id) is not None
    assert not gate.idle, "its own unit was given back, the turn's was not"


async def test_an_abandoned_message_is_not_sent_again():
    chat, codex = _Chat(), _Codex()
    chat.channel.submit("under way")
    feed = SteerFeed(_working(), chat.channel, _to_input)
    feed.start(codex, "thread", "turn")
    await asyncio.wait_for(codex.arrived.wait(), 5)
    await feed.abandon()
    assert chat.waiting() == []


async def test_what_the_last_worker_left_unread_is_followed_too():
    feed = SteerFeed(_working(), None, _to_input)
    key = feed.expect([queued_message("one"), queued_message("two")])
    feed.start(_Codex(), "thread", "turn")
    assert _unread(feed) == ["one", "two"]
    feed.observe("item/completed", {"item": {"type": "userMessage", "clientId": key}})
    assert _unread(feed) == []
    assert feed.expect([]) != key
    assert _unread(feed) == []
    await feed.finish()
    await feed.abandon()
