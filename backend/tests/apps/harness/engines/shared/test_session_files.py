"""The folders of the chats, and the program that finds and removes them."""

from __future__ import annotations

import os
import uuid
from collections.abc import Collection
from pathlib import Path

import pytest

from apps.harness.engines.shared.session_files import (
    SESSIONS_ROOT,
    RecordLayout,
    SessionFiles,
    remove_orphans,
)
from tests.apps.harness.support.local_guest import LocalGuest

LAYOUT = RecordLayout(
    engine="claude",
    record="projects/*/{id}.jsonl",
    begun=('"asked"', '"said"'),
    homes=("config", "config/resume-*"),
)
SESSION = str(uuid.uuid4())


class _Chat:
    """The folder of one chat in a workspace on this machine."""

    def __init__(self, guest: LocalGuest) -> None:
        self.guest, self.id = guest, uuid.uuid4()
        self.files = SessionFiles(guest, LAYOUT, str(self.id))
        self.path = guest.path(self.files.path)

    def record(self, home: str, *lines: str, at: int = 0) -> Path:
        path = self.path / home / f"projects/-workspace/{SESSION}.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text("".join(f"{line}\n" for line in lines))
        if at:
            os.utime(path, (at, at))
        return path


@pytest.fixture
def guest(tmp_path: Path) -> LocalGuest:
    """Return a workspace without any chat."""
    return LocalGuest(tmp_path / "workspace")


@pytest.fixture
def chat(guest: LocalGuest) -> _Chat:
    """Return a chat that has no folder yet."""
    return _Chat(guest)


def test_a_new_session_begins_in_the_first_home(chat):
    assert chat.files.path == f"{SESSIONS_ROOT}/claude/{chat.id}"
    assert chat.files.first_home == f"{chat.files.path}/config"
    with pytest.raises(ValueError, match="hexadecimal"):
        SessionFiles(chat.guest, LAYOUT, "../../etc")


async def test_the_record_of_a_session_is_found_in_any_home(chat):
    assert await chat.files.find(SESSION) == ""
    chat.record("config/resume-1a", "{}", '{"said": 1}')
    assert await chat.files.find(SESSION) == f"{chat.files.path}/config/resume-1a"
    assert await chat.files.find(str(uuid.uuid4())) == ""


async def test_the_latest_record_counts(chat):
    """A session was copied from folder to folder; the last one went on with it."""
    chat.record("config/resume-2", '"asked"', at=300)
    chat.record("config/resume-1", '"asked"', at=200)
    chat.record("config", '"asked"', at=100)
    assert await chat.files.find(SESSION) == f"{chat.files.path}/config/resume-2"


async def test_a_record_nobody_has_said_anything_in_is_none(chat):
    chat.record("config", '{"type": "mode"}')
    assert await chat.files.find(SESSION) == ""


async def test_a_record_behind_a_link_is_none(chat, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    chat.record("config", '"asked"')
    (chat.path / "config").rename(elsewhere / "config")
    (chat.path / "config").symlink_to(elsewhere / "config")
    assert await chat.files.find(SESSION) == ""


async def test_clearing_a_folder_leaves_those_of_other_chats(chat, guest):
    other = _Chat(guest)
    kept = other.record("config", '"asked"')
    chat.record("config", '"asked"')
    await chat.files.clear()
    await chat.files.clear()
    assert (chat.path.exists(), kept.exists()) == (False, True)


async def test_clearing_never_follows_a_link(chat, guest, tmp_path):
    precious = tmp_path / "precious"
    precious.mkdir()
    chat.path.parent.mkdir(parents=True)
    chat.path.symlink_to(precious)
    await chat.files.clear()
    assert (chat.path.is_symlink(), precious.exists()) == (False, True)

    chat.path.parent.rmdir()
    (precious / str(chat.id)).mkdir()
    chat.path.parent.symlink_to(precious)
    with pytest.raises(RuntimeError, match="remove"):
        await chat.files.clear()
    assert (precious / str(chat.id)).exists()


async def test_only_the_folders_of_chats_that_are_gone_are_removed(guest):
    asked: list[set[uuid.UUID]] = []
    chats = [_Chat(guest) for _ in range(3)]

    async def existing(ids: Collection[uuid.UUID]) -> Collection[uuid.UUID]:
        asked.append(set(ids))
        return [chats[0].id]

    assert await remove_orphans(guest, existing) == 0
    assert asked == [], "there is nothing to ask for"
    for chat in chats:
        chat.record("config", '"asked"')
    stray = guest.path(SESSIONS_ROOT) / "claude/notes"
    stray.mkdir()
    assert await remove_orphans(guest, existing) == 2
    assert asked == [{chat.id for chat in chats}]
    assert [chat.path.exists() for chat in chats] == [True, False, False]
    assert stray.exists(), "OpenCuria did not name it"
