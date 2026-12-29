"""Tests for provider-account scope, revocation monitoring and answer holders."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Iterable
from typing import Any

import pytest
from django.db import OperationalError
from structlog.testing import capture_logs
from typing_extensions import override

from apps.harness.interactions.service import InteractionService
from apps.harness.models.provider_turns import ProviderTurn
from apps.harness.models.sessions import HarnessSession
from apps.harness.provider_turns.service import ProviderTurnService
from apps.harness.runs import provider_turns
from apps.harness.runs.provider_turns import (
    REVOKED_MESSAGE,
    ProviderTurnLifecycle,
    ProviderTurnLifecyclePorts,
)
from apps.harness.runs.state import RunRegistry
from common.database_outages import outlast_outage
from tests.apps.harness.support.helpers import poll_until

TURN = str(uuid.UUID(int=1))
OTHER_TURN = str(uuid.UUID(int=2))


class Turns(ProviderTurnService):
    """In-memory answer snapshots; records every durable call."""

    def __init__(self) -> None:
        super().__init__()
        self.states: dict[str, ProviderTurn] = {}
        self.reasons: dict[str, str] = {}
        self.reason_error: Exception | None = None
        self.calls: list[tuple[str, ...]] = []

    def add(
        self,
        turn_id: str = TURN,
        *,
        active: bool = True,
        holders: Iterable[str] = (),
        monitor: bool = False,
    ) -> ProviderTurn:
        state = ProviderTurn(
            active=active, holder_tokens=list(holders), monitor_required=monitor
        )
        self.states[turn_id] = state
        return state

    @override
    def get(self, turn_id: uuid.UUID | str) -> ProviderTurn | None:
        return self.states.get(str(turn_id))

    @override
    def register_use(
        self,
        turn_id: uuid.UUID | str,
        account_id: uuid.UUID | str | None,
        provider: str | None = None,
    ) -> None:
        self.calls.append(("use", str(turn_id), str(account_id)))

    @override
    def cancellation_reason(self, turn_id: uuid.UUID | str) -> str:
        if self.reason_error is not None:
            raise self.reason_error
        return self.reasons.get(str(turn_id), "")

    @override
    def finish_once(self, turn_id: uuid.UUID | str, holder: str) -> bool:
        self.calls.append(("finish", str(turn_id), holder))
        state = self.states.get(str(turn_id))
        if state is None or holder not in state.holder_tokens:
            return False
        state.holder_tokens.remove(holder)
        return True

    @override
    def set_monitor_required(self, turn_id: uuid.UUID | str) -> None:
        self.calls.append(("set_monitor", str(turn_id)))
        self.states[str(turn_id)].monitor_required = True

    @override
    def clear_monitor_required(self, turn_id: uuid.UUID | str) -> None:
        self.calls.append(("clear_monitor", str(turn_id)))
        state = self.states.get(str(turn_id))
        if state is not None:
            state.monitor_required = False


async def _drop(_event: Any, _data: dict[str, Any], _workspace_id: str) -> None:
    return None


class Interactions(InteractionService):
    def __init__(self) -> None:
        super().__init__(emit=_drop, is_running=lambda _session_id: False)
        self.rejected: list[set[str]] = []

    @override
    async def reject_sessions(self, keys: set[str]) -> None:
        self.rejected.append(set(keys))


class Harness:
    def __init__(self, turns: Turns | None = None) -> None:
        self.registry = RunRegistry()
        self.roots: dict[str, dict[str, Any]] = {}
        self.turns = turns or Turns()
        self.interactions = Interactions()
        self.cancelled: list[str] = []
        self.tasks: dict[str, asyncio.Task[object]] = {}
        self.children: dict[str, list[str]] = {}
        self.lifecycle = ProviderTurnLifecycle(
            ProviderTurnLifecyclePorts(
                cancel_owned_task=self.cancelled.append,
                descendant_keys=lambda key: {key, *self.children.get(key, [])},
                owned_run_task=self.tasks.get,
                provider_turn_roots=self.roots,
                provider_turn_service=self.turns,
                spawn_background=asyncio.ensure_future,
                interactions=self.interactions,
                run_registry=self.registry,
            )
        )

    def run(
        self, key: str, parent: str | None = None, **context: Any
    ) -> dict[str, Any]:
        """Attach a live run context, linked to *parent* when given."""
        full = {"session_id": key, **context}
        self.registry.attach_context(key, full)
        if parent is not None:
            self.registry.link_parent(key, parent)
        return full


@pytest.fixture
def harness() -> Harness:
    return Harness()


@pytest.fixture
def unregistered(monkeypatch) -> list[tuple[set[uuid.UUID], asyncio.Event]]:
    calls: list[tuple[set[uuid.UUID], asyncio.Event]] = []

    def record(account_ids: Iterable[uuid.UUID], *, event: asyncio.Event) -> None:
        calls.append((set(account_ids), event))

    monkeypatch.setattr(provider_turns, "unregister_revocation_listener", record)
    return calls


def _session(key: str, parent: str | None = None) -> HarnessSession:
    return HarnessSession(
        id=uuid.UUID(key), parent_id=uuid.UUID(parent) if parent else None
    )


def _key() -> str:
    return str(uuid.uuid4())


def _sleeper() -> asyncio.Task[object]:
    return asyncio.create_task(asyncio.sleep(60))


def test_context_is_found_at_the_session_or_a_live_ancestor(harness) -> None:
    root, child, grandchild = _key(), _key(), _key()
    root_context = harness.run(root, provider_turn_id=TURN)
    harness.run(child, parent=root)

    assert harness.lifecycle.context(_session(root)) is root_context
    assert harness.lifecycle.context(_session(child)) is root_context
    # An unindexed child falls back to its persisted parent.
    assert harness.lifecycle.context(_session(grandchild, child)) is root_context
    assert harness.lifecycle.context(_session(_key())) == {}


def test_context_lookup_ends_on_an_ancestry_cycle(harness) -> None:
    first, second = _key(), _key()
    harness.run(first, parent=second)
    harness.run(second, parent=first)

    assert harness.lifecycle.context(_session(first)) == {}


async def test_register_use_fences_only_a_known_turn_and_account(harness) -> None:
    account = uuid.uuid4()

    await harness.lifecycle.register_use(TURN, account)
    await harness.lifecycle.register_use(None, account)
    await harness.lifecycle.register_use(TURN, None)

    assert harness.turns.calls == [("use", TURN, str(account))]


async def test_revocation_message_comes_from_the_run_or_the_durable_turn(
    harness,
) -> None:
    marked, durable, live = _key(), _key(), _key()
    harness.run(marked, provider_turn_id=TURN, provider_revocation_message="Gone")
    harness.run(durable, provider_turn_id=OTHER_TURN)
    harness.run(live, provider_turn_id=str(uuid.uuid4()))
    harness.turns.reasons[OTHER_TURN] = "account_removed"

    assert await harness.lifecycle.revocation_message(_session(marked)) == "Gone"
    assert (
        await harness.lifecycle.revocation_message(_session(durable)) == REVOKED_MESSAGE
    )
    assert await harness.lifecycle.revocation_message(_session(live)) == ""
    assert await harness.lifecycle.revocation_message(_session(_key())) == ""


async def test_finish_turn_releases_the_answer_holder_once(harness) -> None:
    harness.turns.add(holders=["run-1"])
    context = {"provider_turn_id": TURN, "provider_turn_holder": "run-1"}

    await harness.lifecycle.finish_turn(context)
    await harness.lifecycle.finish_turn(context)
    await harness.lifecycle.finish_turn({"provider_turn_id": TURN})

    assert harness.turns.calls == [("finish", TURN, "run-1")]
    assert context["provider_turn_finished"] is True


async def test_finish_turn_after_revocation_joins_followers_first(harness) -> None:
    harness.turns.add(holders=["run-1", "title"])
    follower = _sleeper()
    harness.roots[TURN] = {
        "provider_turn_id": TURN,
        "provider_followup_tasks": {"title": follower},
    }
    context = {
        "provider_turn_id": TURN,
        "provider_turn_holder": "run-1",
        "provider_revocation_message": REVOKED_MESSAGE,
    }

    await harness.lifecycle.finish_turn(context)

    assert follower.cancelled()
    assert harness.turns.calls == [
        ("finish", TURN, "title"),
        ("finish", TURN, "run-1"),
    ]


async def test_finish_hold_ends_the_monitor_once_nothing_holds_the_answer(
    harness, unregistered
) -> None:
    harness.turns.add(holders=["run-1", "title"])
    monitor, follower = _sleeper(), _sleeper()
    event = asyncio.Event()
    accounts = {uuid.uuid4()}
    harness.roots[TURN] = root = {
        "provider_turn_id": TURN,
        "provider_monitor_task": monitor,
        "provider_followup_tasks": {"title": follower},
        "provider_revocation_accounts": accounts,
        "provider_revocation_event": event,
    }

    await harness.lifecycle.finish_hold(TURN, "title")

    assert root["provider_followup_tasks"] == {}
    assert TURN in harness.roots
    assert not monitor.cancelling()

    await harness.lifecycle.finish_hold(TURN, "run-1")

    assert monitor.cancelling()
    assert TURN not in harness.roots
    assert unregistered == [(accounts, event)]
    follower.cancel()


async def test_a_required_monitor_outlives_the_last_holder(harness) -> None:
    harness.turns.add(monitor=True)
    monitor = _sleeper()
    harness.roots[TURN] = root = {
        "provider_turn_id": TURN,
        "provider_monitor_task": monitor,
    }

    await harness.lifecycle.maybe_finish_monitor(root)
    assert harness.roots[TURN] is root
    assert not monitor.cancelling()

    harness.turns.states[TURN].active = False
    await harness.lifecycle.maybe_finish_monitor(root)
    assert TURN not in harness.roots
    assert monitor.cancelling()


async def test_finish_hold_without_a_root_only_releases_the_holder(harness) -> None:
    await harness.lifecycle.finish_hold(TURN, "summary")

    assert harness.turns.calls == [("finish", TURN, "summary")]


async def test_watch_followup_keeps_the_task_under_its_holder(harness) -> None:
    context: dict[str, Any] = {}
    task = _sleeper()

    harness.lifecycle.watch_followup(context, task, "title")

    assert context["provider_followup_tasks"] == {"title": task}
    task.cancel()


async def _monitor(
    harness: Harness,
    session_key: str,
    context: dict[str, Any],
    accounts: set[uuid.UUID],
) -> asyncio.Event:
    event = asyncio.Event()
    await asyncio.wait_for(
        harness.lifecycle.monitor_turn(
            session=_session(session_key),
            context=context,
            event=event,
            watched_accounts=accounts,
        ),
        timeout=5,
    )
    return event


async def test_the_monitor_ends_with_its_turn(harness, unregistered) -> None:
    root = _key()
    context = harness.run(root, provider_turn_id=TURN)
    harness.roots[TURN] = context
    harness.turns.add(active=False)
    accounts = {uuid.uuid4()}

    event = await _monitor(harness, root, context, accounts)

    assert (accounts, event) in unregistered
    assert TURN not in harness.roots
    assert harness.turns.calls == []


async def test_a_revoked_turn_stops_its_runs_and_followers(
    harness, unregistered
) -> None:
    root, child, other = _key(), _key(), _key()
    context = harness.run(root, provider_turn_id=TURN)
    child_context = harness.run(child, parent=root, provider_turn_id=TURN)
    other_context = harness.run(other, parent=root, provider_turn_id=OTHER_TURN)
    harness.children[root] = [child, other]
    harness.tasks.update({root: _sleeper(), child: _sleeper(), other: _sleeper()})
    follower = _sleeper()
    harness.roots[TURN] = root_entry = {
        "provider_turn_id": TURN,
        "provider_followup_tasks": {"title": follower},
    }
    state = harness.turns.add(holders=["run-1"])
    harness.turns.reasons[TURN] = "account_removed"

    async def release_after_stop() -> None:
        await asyncio.wait({harness.tasks[root]})
        await asyncio.sleep(0.05)
        harness.turns.finish_once(TURN, "run-1")

    releaser = asyncio.create_task(release_after_stop())
    await _monitor(harness, root, context, set())
    await releaser

    assert context["provider_revocation_message"] == REVOKED_MESSAGE
    assert child_context["provider_revocation_message"] == REVOKED_MESSAGE
    assert "provider_revocation_message" not in other_context
    assert root_entry["provider_revocation_message"] == REVOKED_MESSAGE
    assert harness.roots == {}
    assert harness.tasks[root].cancelled()
    assert harness.tasks[child].cancelled()
    assert not harness.tasks[other].done()
    assert follower.cancelled()
    assert harness.interactions.rejected == [{root, child}]
    # The monitor flag is cleared only after the last holder let go.
    assert harness.turns.calls[-2:] == [
        ("finish", TURN, "run-1"),
        ("clear_monitor", TURN),
    ]
    assert ("set_monitor", TURN) in harness.turns.calls
    assert state.monitor_required is False
    harness.tasks[other].cancel()


class AwayAtFirst(Turns):
    """A database that restarts: every second call finds it gone."""

    def __init__(self) -> None:
        super().__init__()
        self.failures = 0

    def _fail_every_second_time(self) -> None:
        self.failures += 1
        if self.failures % 2:
            raise OperationalError("server closed the connection unexpectedly")

    @override
    def get(self, turn_id: uuid.UUID | str) -> ProviderTurn | None:
        self._fail_every_second_time()
        return super().get(turn_id)

    @override
    def cancellation_reason(self, turn_id: uuid.UUID | str) -> str:
        self._fail_every_second_time()
        return super().cancellation_reason(turn_id)

    @override
    def finish_once(self, turn_id: uuid.UUID | str, holder: str) -> bool:
        self._fail_every_second_time()
        return super().finish_once(turn_id, holder)


async def test_a_database_that_restarts_ends_no_run(monkeypatch, unregistered) -> None:
    monkeypatch.setattr(
        outlast_outage, "__kwdefaults__", {"seconds": 5.0, "interval": 0.001}
    )
    turns = AwayAtFirst()
    harness = Harness(turns)
    root = _key()
    context = harness.run(root, provider_turn_id=TURN, provider_turn_holder="run-1")
    harness.roots[TURN] = context
    state = turns.add(holders=["run-1"])

    monitor = asyncio.create_task(_monitor(harness, root, context, set()))
    await poll_until(lambda: turns.failures >= 4)
    assert not monitor.done()
    await harness.lifecycle.finish_turn(context)
    state.active = False
    await monitor

    assert harness.cancelled == []
    assert turns.calls == [("finish", TURN, "run-1")]
    assert harness.roots == {}


async def test_a_broken_monitor_stops_every_run_of_its_turn(
    harness, unregistered
) -> None:
    root, child, other = _key(), _key(), _key()
    context = harness.run(root, provider_turn_id=TURN)
    harness.run(child, parent=root, provider_turn_id=TURN)
    harness.run(other, provider_turn_id=OTHER_TURN)
    harness.turns.add(holders=["run-1"])
    harness.turns.reason_error = RuntimeError("database unavailable")
    accounts = {uuid.uuid4()}

    with capture_logs() as logs:
        event = await _monitor(harness, root, context, accounts)

    assert sorted(harness.cancelled) == sorted([root, child])
    assert [log["event"] for log in logs] == ["provider_turn_monitor_failed"]
    assert (accounts, event) in unregistered


async def test_cancelling_the_monitor_propagates_and_unregisters(
    harness, unregistered
) -> None:
    root = _key()
    context = harness.run(root, provider_turn_id=TURN)
    harness.turns.add(holders=["run-1"])
    event = asyncio.Event()
    monitor = asyncio.create_task(
        harness.lifecycle.monitor_turn(
            session=_session(root),
            context=context,
            event=event,
            watched_accounts=set(),
        )
    )
    await asyncio.sleep(0.05)

    monitor.cancel()

    with pytest.raises(asyncio.CancelledError):
        await monitor
    assert unregistered == [(set(), event)]
    assert harness.cancelled == []


async def _between_two_polls(expired: asyncio.Event) -> None:
    """Follow a turn like the monitor: a wait inside it has just timed out."""
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(0):
            await expired.wait()
    await expired.wait()


async def test_a_turn_that_moved_is_no_longer_followed(harness, unregistered) -> None:
    follower = _sleeper()
    monitor = asyncio.create_task(_between_two_polls(asyncio.Event()))
    accounts, event = {uuid.uuid4()}, asyncio.Event()
    context = {
        "provider_turn_id": TURN,
        "provider_monitor_task": monitor,
        "provider_followup_tasks": {"title": follower},
        "provider_revocation_accounts": accounts,
        "provider_revocation_event": event,
    }
    harness.roots[TURN] = context
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert monitor.cancelling()  # By its own timeout, which ends in a moment.

    harness.lifecycle.forget_turn({"provider_turn_id": TURN})  # A subagent's.
    assert harness.roots == {TURN: context}
    harness.lifecycle.forget_turn(context)

    ended, _ = await asyncio.wait({monitor, follower}, timeout=1)
    assert ended == {monitor, follower}
    assert harness.roots == {}
    assert unregistered == [(accounts, event)]
    assert harness.turns.calls == []


async def test_background_work_of_roots_and_runs_is_cancelled(harness) -> None:
    monitor, title, summary = _sleeper(), _sleeper(), _sleeper()
    root_context = {
        "provider_turn_id": TURN,
        "provider_monitor_task": monitor,
        "provider_followup_tasks": {"title": title},
    }
    harness.roots[TURN] = root_context
    run_context = harness.run(_key(), provider_followup_tasks={"summary": summary})

    contexts = harness.lifecycle.cancel_background_work()

    assert {id(item) for item in contexts} == {id(root_context), id(run_context)}
    assert all(task.cancelling() for task in (monitor, title, summary))
    await asyncio.gather(monitor, title, summary, return_exceptions=True)


async def test_shutdown_releases_holders_and_settles_monitors(
    harness, unregistered
) -> None:
    harness.turns.add(holders=["run-1", "title"])
    harness.turns.add(OTHER_TURN, holders=["run-2"])
    monitor, title = _sleeper(), _sleeper()
    event, accounts = asyncio.Event(), {uuid.uuid4()}
    confirmed = harness.run(
        _key(),
        provider_turn_id=TURN,
        provider_turn_holder="run-1",
        provider_monitor_task=monitor,
        provider_followup_tasks={"title": title},
        provider_revocation_accounts=accounts,
        provider_revocation_event=event,
    )
    unconfirmed = {
        "provider_turn_id": OTHER_TURN,
        "provider_turn_holder": "run-2",
        "cleanup_confirmed": False,
    }

    await harness.lifecycle.shutdown((unconfirmed,))

    assert monitor.cancelled()
    assert title.cancelled()
    assert (accounts, event) in unregistered
    assert ("finish", TURN, "title") in harness.turns.calls
    assert ("finish", TURN, "run-1") in harness.turns.calls
    # An unconfirmed external cleanup keeps its answer holder for recovery.
    assert ("finish", OTHER_TURN, "run-2") not in harness.turns.calls
    assert ("clear_monitor", TURN) in harness.turns.calls
    assert ("clear_monitor", OTHER_TURN) not in harness.turns.calls
    assert confirmed["provider_turn_finished"] is True
