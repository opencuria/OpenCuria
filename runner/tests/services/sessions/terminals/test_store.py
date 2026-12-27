"""Records of terminals, read by the runner's next process."""

from __future__ import annotations

import dataclasses
import uuid
from pathlib import Path

from src.services.sessions.terminals.store import TerminalRecord, TerminalStore

RECORD = TerminalRecord(
    terminal_id="t1",
    workspace_id=uuid.UUID(int=1),
    instance_id="guest",
    control_path="/control/t1",
    owner="alice",
    attached_at=100.5,
    used_at=90.25,
)


async def test_the_next_process_reads_what_was_recorded(tmp_path: Path) -> None:
    anonymous = dataclasses.replace(RECORD, terminal_id="t2", owner=None, used_at=5)
    store = TerminalStore(tmp_path)
    await store.add(RECORD)
    await store.add(anonymous)

    # The least recently used one comes first.
    assert await TerminalStore(tmp_path).records() == [anonymous, RECORD]
    assert (tmp_path / "terminals.sqlite3").stat().st_mode & 0o777 == 0o600


async def test_times_of_known_terminals_change_together(tmp_path: Path) -> None:
    store = TerminalStore(tmp_path)
    await store.add(RECORD)

    await store.save_times([("t1", 200, 150), ("gone", 1, 2)])

    [record] = await store.records()
    assert record == dataclasses.replace(RECORD, attached_at=200, used_at=150)


async def test_a_terminal_stays_recorded_until_its_end_is_proven(
    tmp_path: Path,
) -> None:
    store = TerminalStore(tmp_path)
    await store.add(RECORD)

    await store.close("t1")
    assert await store.records() == [dataclasses.replace(RECORD, closing=True)]
    await store.forget("t1")
    assert await store.records() == []


async def test_an_id_is_recorded_once(tmp_path: Path) -> None:
    store = TerminalStore(tmp_path)
    assert await store.add(RECORD)
    assert not await store.add(dataclasses.replace(RECORD, owner="mallory"))
    assert await store.records() == [RECORD]
