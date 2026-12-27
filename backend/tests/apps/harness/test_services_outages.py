"""The database goes away under every single query of a run, and no run ends."""

from __future__ import annotations

import re
import traceback
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Any

import pytest
from django.db import OperationalError
from django.db.backends.utils import CursorWrapper

from apps.harness.interactions import service
from apps.harness.models.sessions import HarnessSession
from common.database_outages import outlast_outage
from tests.apps.harness.runs.external_fixtures import begin_external, employ
from tests.apps.harness.runs.handover_fixtures import office
from tests.apps.harness.support.workers import (
    Office,
    Worker,
    answer_of,
    ask,
    pending_permission,
    pending_question,
    poll_until,
    question,
    run_of,
    subagent,
    transcript,
    work,
)

__all__ = ["office"]

#: Where a query came from: the lines of the application, and its first words.
Site = tuple[tuple[tuple[str, int], ...], str]


class Outages:
    """Loses the connection the first time each place of the code asks."""

    def __init__(self) -> None:
        self.lost: set[Site] = set()
        self._down = False

    def meets(self, sql: str) -> bool:
        """Whether the server goes away under *sql*."""
        lines = tuple(
            (frame.filename.rpartition("/backend/")[2], frame.lineno or 0)
            for frame in traceback.extract_stack()
            if "/backend/apps/" in frame.filename
        )
        site = (lines, re.sub(r"\d", "", sql)[:60])
        if not self._down or not lines or site in self.lost:
            return False
        self.lost.add(site)
        return True

    @contextmanager
    def __call__(self) -> Generator[None]:
        """Let the database restart again and again meanwhile."""
        self._down = True
        try:
            yield
        finally:
            self._down = False


@pytest.fixture
def outages(monkeypatch: pytest.MonkeyPatch) -> Outages:
    """A database whose queries under way get lost, at a pace for tests."""
    monkeypatch.setattr(
        outlast_outage, "__kwdefaults__", {"seconds": 20.0, "interval": 0.001}
    )
    monkeypatch.setattr(service, "ANSWER_LOOK_SECONDS", 0.01)
    outages = Outages()
    execute: Callable[..., Any] = CursorWrapper.execute

    def lose(self: CursorWrapper, sql: str, *arguments: Any, **options: Any) -> Any:
        if outages.meets(sql):
            raise OperationalError("server closed the connection unexpectedly")
        return execute(self, sql, *arguments, **options)

    monkeypatch.setattr(CursorWrapper, "execute", lose)
    return outages


async def _ended(worker: Worker, chat: HarnessSession) -> tuple[str, str, str, str]:
    answer = await worker.finished(chat)
    run = await run_of(chat)
    return answer.finish, answer.error, answer.session.status, run.status


def _outputs(parts: list[tuple[str, str, str]]) -> list[tuple[str, str]]:
    """Return state and output of the tool calls of a transcript."""
    return [(state, output) for kind, state, output in parts if kind == "tool"]


@pytest.mark.django_db(transaction=True)
async def test_a_native_run_survives_an_outage_at_every_query(
    office: Office, outages: Outages
) -> None:
    worker = await office.open()
    office.model.titles.set()
    chat = await office.begin(
        worker, "go", [work("a"), work("b")], [ask("c")], [question("which?")]
    )
    with outages():
        request = await pending_permission(chat)
    await worker.allow(request)
    with outages():
        asked = await pending_question(chat)
    await worker.reply(asked, "this")
    with outages():
        assert await _ended(worker, chat) == ("stop", "", "idle", "completed")

    assert len(outages.lost) > 50
    parts = await transcript(chat)
    assert _outputs(parts) == [
        ("completed", "did a"),
        ("completed", "did b"),
        ("completed", "did c"),
        ("completed", '{"answers": [["this"]]}'),
    ]
    assert [output for kind, _, output in parts if kind == "text"] == [
        *("step 0. ", "step 1. ", "step 2. "),
        "go done",
    ]
    assert office.place.done == {"a": 1, "b": 1, "c": 1}
    # Four steps of 10 and 5 tokens, however often they were written.
    session = (await answer_of(chat)).session
    assert session.tokens == {"prompt": 40, "completion": 20, "total": 60}


@pytest.mark.django_db(transaction=True)
async def test_the_answer_of_a_subagent_survives_an_outage(
    office: Office, outages: Outages
) -> None:
    worker = await office.open()
    office.model.scripts["sub"] = [[work("d")]]
    held = office.place.hold("d")
    chat = await office.begin(worker, "go", [subagent("sub")])
    await poll_until(lambda: office.place.begun["d"])
    with outages():
        held.set()
        assert await _ended(worker, chat) == ("stop", "", "idle", "completed")

    [(state, output)] = _outputs(await transcript(chat))
    assert state == "completed"
    assert "sub done" in output


@pytest.mark.django_db(transaction=True)
async def test_an_engine_run_survives_an_outage_at_every_query(
    office: Office, outages: Outages
) -> None:
    employ(office, "which?")
    worker = await office.open()
    chat = await begin_external(office, worker)
    with outages():
        asked = await pending_question(chat)
    await worker.reply(asked, "this")
    with outages():
        assert await _ended(worker, chat) == ("stop", "", "idle", "completed")

    answer = await answer_of(chat)
    assert answer.content == "this."
    assert answer.session.tokens == {"prompt": 10, "completion": 5, "total": 15}
