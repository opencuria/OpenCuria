"""The durable ids of requests and what they tell the runner's next process."""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from src.services import request_store
from src.services.request_store import CommandRecord, RequestStore, configured
from src.services.steady_clock import CLOCK

COMMAND = CommandRecord(
    "c1", uuid.UUID(int=1), "instance", {"boot_id": "b"}, "/control/c1", 5000.0
)


@pytest.fixture
def store(tmp_path: Path) -> RequestStore:
    return RequestStore(tmp_path)


async def test_a_request_is_accepted_once_also_by_the_next_process(
    store: RequestStore, tmp_path: Path
) -> None:
    assert await store.accept("r1")
    assert not await store.accept("r1")
    after_restart = RequestStore(tmp_path)
    assert not await after_restart.accept("r1")
    assert await after_restart.accept("r2")
    assert await after_restart.commands() == []


async def test_commands_are_listed_until_their_end_is_settled(
    store: RequestStore, tmp_path: Path
) -> None:
    other = replace(COMMAND, request_id="c2", control_path="/control/c2")
    assert await store.accept("c1", COMMAND)
    assert await store.accept("c2", other)
    assert not await store.accept("c1", COMMAND)

    assert await store.end_command("c1") == replace(COMMAND, ending=True)
    assert await store.end_command("c1") is None
    after_restart = RequestStore(tmp_path)
    assert await after_restart.commands() == [replace(COMMAND, ending=True), other]

    await after_restart.settle_command("c1")
    await after_restart.settle_command("c2")
    assert await after_restart.commands() == []
    assert await after_restart.end_command("c2") is None
    assert not await after_restart.accept("c2", other)


async def test_only_commands_can_be_ended(store: RequestStore) -> None:
    await store.accept("r1")
    assert await store.end_command("r1") is None
    assert await store.end_command("unknown") is None


async def test_a_forgotten_request_may_be_accepted_again(store: RequestStore) -> None:
    await store.accept("c1", COMMAND)
    await store.forget("c1")
    assert await store.commands() == []
    assert await store.accept("c1", COMMAND)


async def test_old_requests_make_room(store: RequestStore) -> None:
    await store.accept("old")
    later = CLOCK.now() + request_store._KNOWN_SECONDS + 1
    with patch.object(CLOCK, "now", return_value=later):
        await store.accept("new")
        assert not await store.accept("new")
        assert await store.accept("old")


async def test_a_command_stays_until_its_end_is_settled_however_old(
    store: RequestStore,
) -> None:
    """Its guest may have been away all the time: nobody else would end it."""
    other = replace(COMMAND, request_id="c2", control_path="/control/c2")
    await store.accept("c1", COMMAND)
    await store.accept("c2", other)
    await store.end_command("c2")
    later = CLOCK.now() + 30 * 24 * 60 * 60
    with patch.object(CLOCK, "now", return_value=later):
        await store.accept("new")
        assert await store.commands() == [COMMAND, replace(other, ending=True)]


async def test_what_was_asked_is_not_on_the_disk(tmp_path: Path) -> None:
    """Only names of requests and guest processes are recorded."""
    await RequestStore(tmp_path).accept("c1", COMMAND)
    with sqlite3.connect(tmp_path / "requests.sqlite3") as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(requests)")}
    db.close()
    assert columns == {
        "request_id",
        "accepted_at",
        "state",
        "workspace_id",
        "instance_id",
        "guest_token",
        "control_path",
        "deadline",
    }
    assert (tmp_path / "requests.sqlite3").stat().st_mode & 0o777 == 0o600


def test_requests_need_a_store(store: RequestStore) -> None:
    assert configured(store) is store
    with pytest.raises(RuntimeError, match="not configured"):
        configured(None)
