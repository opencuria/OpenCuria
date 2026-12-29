"""How a chat goes on with the session of its program, from turn to turn."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest

from apps.harness.contracts.handover import HandoverFailedError
from apps.harness.engines.shared.retelling import BROKE_OFF, UNANSWERED
from apps.harness.engines.shared.session import (
    EngineSession,
    SessionBinding,
    read_binding,
)
from apps.harness.engines.shared.session_files import RecordLayout, SessionFiles
from apps.harness.providers.base import LLMMessage
from tests.apps.harness.support.local_guest import LocalGuest

LAYOUT = RecordLayout("codex", "{id}.jsonl", ("asked",))
SESSION = str(uuid.uuid4())
HISTORY = [
    LLMMessage(role="user", content="Hello."),
    LLMMessage(role="assistant", content="Hi."),
    LLMMessage(role="user", content="Do it."),
]


class _Chat:
    """A chat, its stored engine state and its folder."""

    def __init__(self, root: Path) -> None:
        self.files = SessionFiles(LocalGuest(root), LAYOUT, str(uuid.uuid4()))
        self.folder = root / self.files.path.removeprefix("/workspace/")
        self.state: dict[str, Any] = {}

    async def store(self, state: dict[str, Any]) -> None:
        self.state = state

    @property
    def binding(self) -> SessionBinding:
        return read_binding(self.state, "")

    def turn(self) -> EngineSession:
        return EngineSession(self.binding, self.store)

    async def located(self, *, adopted: bool = False) -> EngineSession:
        turn = self.turn()
        await turn.locate(self.files, adopted=adopted)
        return turn

    def record(self) -> None:
        home = self.folder / "config"
        home.mkdir(parents=True, exist_ok=True)
        (home / f"{SESSION}.jsonl").write_text("asked\n")


@pytest.fixture
def chat(tmp_path: Path) -> _Chat:
    """Return a chat that has no session yet."""
    return _Chat(tmp_path / "workspace")


def _texts(messages: list[LLMMessage]) -> list[object]:
    return [message.content for message in messages]


async def test_a_session_goes_on_where_its_record_lies(chat):
    first = await chat.located()
    assert (first.id, first.home) == ("", chat.files.first_home)
    assert first.told(HISTORY) == HISTORY, "a new session is told of the chat"

    await first.begin(SESSION, {"tools": "a"})
    assert chat.state == {"tools": "a", "session": {"id": SESSION, "open": True}}
    chat.record()
    await first.settle()
    assert chat.state == {"tools": "a", "session": {"id": SESSION, "open": False}}

    second = await chat.located()
    assert (second.id, second.home) == (SESSION, chat.files.first_home)
    assert second.told(HISTORY) == [], "it knows the chat"


async def test_the_model_learns_that_its_last_turn_broke_off(chat):
    await chat.turn().begin(SESSION, {})
    chat.record()
    turn = await chat.located()
    assert turn.id == SESSION, "it goes on all the same"
    asked, note = turn.told(HISTORY)
    assert asked == HISTORY[-1]
    assert note.content == f"{BROKE_OFF} {UNANSWERED}"
    await turn.begin(SESSION, {})
    await turn.settle()
    assert (await chat.located()).told(HISTORY) == [], "that one ended"


@pytest.mark.parametrize("broke_off", [False, True])
async def test_a_session_that_is_gone_is_replaced(chat, broke_off):
    """A workspace was reset; the new session is told of the chat."""
    turn = chat.turn()
    await turn.begin(SESSION, {})
    if not broke_off:
        await turn.settle()
    chat.folder.mkdir(parents=True)
    (chat.folder / "leftover").touch()

    turn = await chat.located()
    assert (turn.id, turn.home) == ("", chat.files.first_home)
    assert not chat.folder.exists(), "nothing of the old one gets in its way"
    expected = [*_texts(HISTORY), BROKE_OFF] if broke_off else _texts(HISTORY)
    assert _texts(turn.told(HISTORY)) == expected
    assert chat.binding.id == SESSION, "until the new one began"


async def test_a_turn_from_another_worker_needs_its_own_session(chat):
    await chat.turn().begin(SESSION, {})
    (chat.folder / "config").mkdir(parents=True)
    with pytest.raises(HandoverFailedError, match="its session is gone"):
        await chat.located(adopted=True)
    assert (chat.folder / "config").exists(), "nothing was touched"
    chat.record()
    assert (await chat.located(adopted=True)).id == SESSION


async def test_a_turn_the_program_did_not_take_changes_nothing(chat):
    await chat.turn().begin(SESSION, {"tools": "a"})
    chat.record()
    before = chat.state
    turn = await chat.located()
    await turn.begin(SESSION, {"tools": "b"})
    await turn.withdraw({"tools": "a"})
    assert chat.state == before
    await turn.settle()
    assert chat.binding.open, "the turn before is still the one that broke off"


async def test_a_session_the_program_refuses_is_forgotten(chat):
    turn = chat.turn()
    await turn.begin(SESSION, {})
    await turn.settle()
    chat.record()
    await (await chat.located()).forget({"provider": "x"})
    assert chat.state == {"provider": "x", "session": {"id": "", "open": False}}
    assert (await chat.located()).told(HISTORY) == HISTORY


async def test_a_note_that_cannot_be_stored_costs_no_answer(chat):
    async def away(state: dict[str, Any]) -> None:
        if not state["session"]["open"]:
            raise ConnectionError("The database is away")
        chat.state = state

    turn = EngineSession(chat.binding, away)
    await turn.begin(SESSION, {})
    await turn.settle()
    assert chat.binding == SessionBinding(SESSION, open=True)


def test_releases_before_1_0_name_the_session_in_the_column():
    """LEGACY(engine-session-copies): what they stored last counts."""
    assert read_binding({}, "") == SessionBinding()
    assert read_binding({"cli_total_cost_usd": 1.0}, SESSION) == SessionBinding(SESSION)
    dirty = {"codex_dirty": True, "codex_generation": "x"}
    assert read_binding(dirty, SESSION) == SessionBinding(SESSION, open=True)
    assert read_binding(dirty, "") == SessionBinding(open=True)
    both = {"session": {"id": str(uuid.uuid4()), "open": True}}
    assert read_binding(both, SESSION) == SessionBinding(SESSION)
