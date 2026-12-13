"""Scrub and readiness proofs, bound to the inspected workspace incarnation."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator
from unittest.mock import AsyncMock

import pytest

from src.config import RunnerSettings
from src.operations.context import active_operation
from src.operations.evidence import WorkspaceEvidence
from src.runtime.json_values import JsonObject
from src.service import WorkspaceService
from src.services.operation_journal import Journal
from tests.support.runtime import runtime_with

WORKSPACE = uuid.UUID(int=31)
INCARNATION: JsonObject = {"runtime": "qemu", "resource_id": "guest-31"}


@pytest.fixture
def journal(tmp_path) -> Iterator[Journal]:
    journal = Journal(str(tmp_path))
    yield journal
    journal.close()


@pytest.fixture
def inspect() -> AsyncMock:
    """The runtime's incarnation probe (identity and state)."""
    return AsyncMock(return_value=(INCARNATION, "stopped"))


@pytest.fixture
def evidence(tmp_path, journal, inspect) -> WorkspaceEvidence:
    service = WorkspaceService(
        runtime_with(workspace_incarnation=inspect),
        RunnerSettings(state_dir=str(tmp_path / "state")),
    )
    return WorkspaceEvidence(service, journal)


def _proof(journal: Journal) -> JsonObject | None:
    return journal.proof(str(WORKSPACE), INCARNATION)


@pytest.mark.parametrize("event", ["scrubbed", "workspace:stopped"])
async def test_a_stopped_credential_free_checkpoint_proves_the_scrub(evidence, event):
    await evidence.checkpoint(WORKSPACE, event, credentials_present=False)

    assert await evidence.scrub_proof(WORKSPACE) is True


@pytest.mark.parametrize(
    ("event", "credentials_present"),
    [
        ("scrubbed", True),
        ("scrubbed", None),
        ("workspace:credentials_injected", False),
    ],
)
async def test_checkpoints_with_credentials_or_other_events_prove_nothing(
    evidence, event, credentials_present
):
    await evidence.checkpoint(WORKSPACE, event, credentials_present=credentials_present)

    assert await evidence.scrub_proof(WORKSPACE) is False


async def test_a_scrub_checkpoint_taken_while_the_guest_ran_proves_nothing(
    evidence, inspect
):
    inspect.return_value = (INCARNATION, "running")
    await evidence.checkpoint(WORKSPACE, "scrubbed", credentials_present=False)
    inspect.return_value = (INCARNATION, "stopped")

    assert await evidence.scrub_proof(WORKSPACE) is False


async def test_a_running_guest_revokes_the_scrub_proof(evidence, journal, inspect):
    await evidence.checkpoint(WORKSPACE, "scrubbed", credentials_present=False)
    inspect.return_value = (INCARNATION, "running")

    assert await evidence.scrub_proof(WORKSPACE) is False
    assert _proof(journal) is None


async def test_an_unproven_incarnation_revokes_the_scrub_proof(
    evidence, journal, inspect
):
    await evidence.checkpoint(WORKSPACE, "scrubbed", credentials_present=False)
    inspect.return_value = None

    assert await evidence.scrub_proof(WORKSPACE) is False
    assert _proof(journal) is None


async def test_a_changed_incarnation_does_not_inherit_the_proof(evidence, inspect):
    await evidence.checkpoint(WORKSPACE, "scrubbed", credentials_present=False)
    inspect.return_value = ({**INCARNATION, "resource_id": "guest-32"}, "stopped")

    assert await evidence.scrub_proof(WORKSPACE) is False


@pytest.mark.parametrize("event", ["injecting", "scrubbing"])
async def test_starting_an_injection_or_scrub_revokes_the_proof_first(
    evidence, journal, inspect, event
):
    await evidence.checkpoint(WORKSPACE, "scrubbed", credentials_present=False)
    inspect.reset_mock()

    await evidence.checkpoint(WORKSPACE, event, credentials_present=None)

    assert _proof(journal) is None
    inspect.assert_not_awaited()


async def test_checkpoints_record_the_inspected_state_and_the_operation(
    evidence, journal, inspect
):
    inspect.return_value = (INCARNATION, "running")

    async def bound() -> None:
        active_operation.set({"operation_id": "op-7"})
        await evidence.checkpoint(
            WORKSPACE, "workspace:created", credentials_present=True
        )

    # A task runs in a copy of the context, so the binding stays inside it.
    await asyncio.create_task(bound())

    assert _proof(journal) == {
        "event": "workspace:created",
        "state": "running",
        "operation_id": "op-7",
        "credentials_present": True,
        "initialized": True,
    }


async def test_a_scrub_checkpoint_does_not_initialize_the_guest(evidence, journal):
    await evidence.checkpoint(WORKSPACE, "scrubbed", credentials_present=False)

    proof = _proof(journal)
    assert proof is not None
    assert (proof["initialized"], proof["operation_id"]) == (False, None)


async def test_a_failed_inspection_writes_no_checkpoint(evidence, journal, inspect):
    await evidence.checkpoint(WORKSPACE, "scrubbed", credentials_present=False)
    inspect.side_effect = ConnectionError("libvirt unreachable")

    await evidence.checkpoint(WORKSPACE, "workspace:stopped", credentials_present=True)

    proof = _proof(journal)
    assert proof is not None
    assert proof["event"] == "scrubbed"
