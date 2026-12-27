"""Credential writes retain journal replay and reject unbound delayed packets."""

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.config import RunnerSettings
from src.operations.commands import CommandResult
from src.operations.executor import OperationExecutor
from src.runtime.json_values import JsonObject
from src.services.operation_journal import Journal
from tests.support.interface import (
    OPERATION,
    FakeWorkspaceService,
    command,
    executor_for,
    make_interface,
    snapshot,
)
from tests.support.waiting import eventually


async def test_credential_replay_returns_ack_without_repeating_secret_write(tmp_path):
    service = FakeWorkspaceService()
    interface = make_interface(service, RunnerSettings(state_dir=str(tmp_path)))
    interface._operations.emit = AsyncMock()
    workspace_id, operation_id = str(uuid.uuid4()), str(uuid.uuid4())
    payload = {
        **command(operation_id, workspace_id),
        "env_vars": {"TOKEN": "NEVER_PERSIST_SECRET"},
    }
    handler = interface._sio.handlers["/"]["task:inject_credentials"]
    assert await handler(payload) == {"ok": True, "credentials_present": True}
    repeated = await handler(payload)
    assert repeated["ok"]
    assert repeated["credentials_present"]
    service.lifecycle.inject_credentials.assert_awaited_once()
    for file in tmp_path.glob("operations.sqlite3*"):
        assert b"NEVER_PERSIST_SECRET" not in file.read_bytes()
    # Every credential write requires a durable operation identity.
    assert await handler({"task_id": "unbound", "workspace_id": workspace_id}) is None
    service.lifecycle.inject_credentials.assert_awaited_once()
    interface._operations.journal.close()


async def test_inspection_does_not_recover_while_disk_helpers_are_active(
    tmp_path, monkeypatch
):
    executor, _, observer = executor_for(tmp_path, snapshot("running"))
    payload = command()
    executor.journal.begin("task:inject_credentials", payload)
    executor.journal.finish(
        payload["operation_id"],
        "workspace:error",
        {
            **payload,
            "outcome_known": False,
            "execution_finished": True,
        },
    )
    observer.recover_interrupted_operation = AsyncMock(return_value="stopped")
    monkeypatch.setattr("src.operations.executor.disk_helpers_active", lambda: True)
    evidence = await executor.inspect(payload)
    observer.recover_interrupted_operation.assert_not_awaited()
    assert not evidence["execution_finished"]
    assert evidence["diagnostic_code"] == "disk_helpers_active"
    executor.journal.close()


@pytest.mark.parametrize("finished", [False, True])
async def test_inspection_reports_only_typed_publication_ownership_conflicts(
    tmp_path, monkeypatch, finished
):
    from src.runtime.recovery import RecoveryConflictError

    executor, _, observer = executor_for(tmp_path, snapshot("stopped"))
    payload = command()
    executor.journal.begin("task:create_image_instance", payload)
    if finished:
        executor.journal.finish(
            payload["operation_id"],
            "image_instance:failed",
            {
                **payload,
                "outcome_known": False,
                "execution_finished": True,
            },
        )
    observer.recover_interrupted_operation = AsyncMock(
        side_effect=RecoveryConflictError("Publication staging file ownership changed")
    )
    monkeypatch.setattr("src.operations.executor.disk_helpers_active", lambda: False)
    evidence = await executor.inspect(payload)
    assert evidence["identity"]["operation_id"] == payload["operation_id"]
    assert evidence["instance_id"] == executor.journal.instance_id
    assert evidence["status"] == "unknown"
    assert not evidence["execution_finished"]
    assert not evidence["quiescent"]
    assert evidence["recovery_blocked_code"] == "publication_ownership_conflict"
    assert evidence["diagnostic"] == "Publication staging file ownership changed"
    observer.recover_interrupted_operation.side_effect = OSError(
        "temporary scan failure"
    )
    with pytest.raises(OSError, match="temporary scan failure"):
        await executor.inspect(payload)
    executor.journal.close()


class _Syncs:
    """The credential sync of a runner process, which its end may interrupt."""

    def __init__(self) -> None:
        self.tokens: list[str] = []
        self.hangs = False

    async def execute(self, event: str, data: JsonObject) -> CommandResult:
        assert event == "task:inject_credentials"
        self.tokens.append(data["env_vars"]["TOKEN"])
        if self.hangs:
            await asyncio.Event().wait()
        result = {"workspace_id": data["workspace_id"], "credentials_present": True}
        return CommandResult(
            "workspace:credentials_injected", result, {**result, "ok": True}
        )


@pytest.fixture
def killed_sync(tmp_path):
    """Start a sync, end its process hard, and return the next one's executor."""

    async def crash() -> tuple[OperationExecutor, _Syncs, SimpleNamespace, AsyncMock]:
        syncs = _Syncs()
        syncs.hangs = True
        killed = OperationExecutor(
            Journal(str(tmp_path), defer_recovery=True), syncs, AsyncMock()
        )
        lost = asyncio.create_task(
            killed.execute("task:inject_credentials", _sync("old"))
        )
        await eventually(lambda: bool(syncs.tokens))
        lost.cancel()
        killed.running[OPERATION].cancel()
        await asyncio.wait({killed.running[OPERATION]})
        killed.journal.close()

        syncs.hangs = False
        observer = SimpleNamespace(
            inventory_for_runner=AsyncMock(return_value=snapshot("running")),
            recover_interrupted_operation=AsyncMock(
                side_effect=AssertionError("The guest must not be touched")
            ),
        )
        emit = AsyncMock()
        journal = Journal(str(tmp_path), defer_recovery=True)
        assert [op_id for op_id, _ in journal.unfinished()] == [OPERATION]
        following = OperationExecutor(journal, syncs, emit, observer=observer)
        return following, syncs, observer, emit

    return crash


def _sync(token: str) -> JsonObject:
    return {**command(), "env_vars": {"TOKEN": token}}


@pytest.mark.parametrize("recovered_first", [True, False])
async def test_an_interrupted_sync_runs_again_with_the_secrets_of_its_next_delivery(
    killed_sync, recovered_first: bool
):
    executor, syncs, observer, emit = await killed_sync()
    if recovered_first:
        await executor.recover_unfinished()
        # Nothing is told: neither a failure nor a success would be true.
        emit.assert_not_awaited()
        assert executor.journal.lookup(OPERATION) is None

    answer = await executor.execute("task:inject_credentials", _sync("new"))
    assert answer is not None
    assert (answer["ok"], answer["credentials_present"]) == (True, True)
    assert syncs.tokens == ["old", "new"]
    # Done now: a copy that was on its way is not executed.
    await executor.execute("task:inject_credentials", _sync("late"))
    await executor.recover_unfinished()
    assert syncs.tokens == ["old", "new"]
    observer.recover_interrupted_operation.assert_not_awaited()


async def test_an_interrupted_sync_does_not_keep_its_workspace_from_other_commands(
    killed_sync,
):
    executor, _, _, _ = await killed_sync()
    await executor.recover_unfinished()
    assert not executor._unresolved
    assert executor.journal.unfinished() == []


async def test_a_sync_that_the_backend_gave_up_never_runs_again(killed_sync):
    executor, syncs, _, emit = await killed_sync()
    await executor.recover_unfinished()
    await executor.inspect_request(command())
    [call] = emit.await_args_list
    assert call.args[0] == "operation:inspection"
    assert call.args[1]["execution_finished"] is True
    assert call.args[1]["quiescent"] is True

    with pytest.raises(ValueError, match="identity collision"):
        await executor.execute("task:inject_credentials", _sync("late"))
    assert syncs.tokens == ["old"]
