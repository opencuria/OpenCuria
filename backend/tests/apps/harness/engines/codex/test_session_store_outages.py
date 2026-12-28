"""The checkpoint of a finished turn while the database is away."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.db import InterfaceError, OperationalError

from apps.harness.engines.codex.session_store import CodexSessionStore, home_for
from apps.harness.repositories.engine_transcripts import (
    HarnessEngineRepository,
    OwnedCheckpoint,
)
from common.database_outages import outlast_outage
from tests.apps.harness.engines.codex.codex_fixtures import snapshot

THREAD, GENERATION = str(uuid.uuid4()), str(uuid.uuid4())


class Repository(HarnessEngineRepository):
    """Loses the first call of each kind."""

    calls: list[str]
    stored: OwnedCheckpoint

    @classmethod
    def _call(cls, name: str, error: Exception) -> None:
        cls.calls.append(name)
        if cls.calls.count(name) == 1:
            raise error

    @staticmethod
    def replace_owned_checkpoint(checkpoint: OwnedCheckpoint) -> None:
        Repository._call("replace", OperationalError("the database is shutting down"))
        Repository.stored = checkpoint

    @staticmethod
    def list_transcript_entries(*_key: object, **_fields: object) -> list[Any]:
        Repository._call("list", InterfaceError("connection already closed"))
        stored = Repository.stored
        return [
            {
                "uuid": stored.generation,
                "generation": stored.generation,
                "snapshot": stored.snapshot,
            }
        ]


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> CodexSessionStore:
    """A store whose database restarts, at a pace for tests."""
    monkeypatch.setattr(
        outlast_outage, "__kwdefaults__", {"seconds": 5.0, "interval": 0.001}
    )
    Repository.calls = []
    return CodexSessionStore(
        session_id=uuid.uuid4(),
        run_id=uuid.uuid4(),
        owner_token=uuid.uuid4(),
        repository=Repository,
    )


async def test_an_outage_delays_the_checkpoint(store: CodexSessionStore) -> None:
    """Without it a turn that is done would fail, and its thread be lost."""
    await store.save(THREAD, GENERATION, snapshot(store.session_id))
    loaded = await store.load(THREAD, home_for(str(store.session_id)))
    assert loaded["generation"] == GENERATION
    assert Repository.calls == ["replace", "replace", "list", "list"]


async def test_a_run_that_lost_its_owner_stores_nothing(
    store: CodexSessionStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only an outage is worth another attempt."""
    calls: list[OwnedCheckpoint] = []

    def superseded(checkpoint: OwnedCheckpoint) -> None:
        calls.append(checkpoint)
        raise RuntimeError("Codex checkpoint ownership superseded")

    monkeypatch.setattr(
        Repository, "replace_owned_checkpoint", staticmethod(superseded)
    )
    with pytest.raises(RuntimeError, match="superseded"):
        await store.save(THREAD, GENERATION, snapshot(store.session_id))
    assert len(calls) == 1
    assert not store.external_session_id
