"""Fail-closed ownership, cancellation and state contracts."""

from __future__ import annotations

import asyncio
import copy
import uuid
from typing import Any

import pytest
from asgiref.sync import async_to_sync

from apps.harness.contracts.engine import RunOptions
from apps.harness.engines.codex.protocol import CodexProtocol, CodexProtocolError
from apps.harness.engines.codex.session_store import (
    CodexSessionStore,
    home_for,
    validate_snapshot,
)
from apps.harness.engines.codex.turn import CodexSession
from apps.harness.tools.base import ToolRegistry
from tests.apps.harness.engines.codex.codex_fixtures import (
    QueueStream,
    auth,
    codex_engine,
    snapshot,
)


async def test_rpc_cancellation_fails_other_requests_and_drains_tasks():
    stream = QueueStream()
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
        return {}

    rpc = CodexProtocol(stream, handler)
    await stream.input.put(
        b'{"id":"managed-task","method":"item/tool/call","params":{}}\n'
    )
    following = asyncio.create_task(rpc.event())
    await asyncio.wait_for(started.wait(), 1)
    first = asyncio.create_task(rpc.request("turn/start", {}))
    second = asyncio.create_task(rpc.request("account/read", {}))
    await stream.output.get()
    await stream.output.get()
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    with pytest.raises(CodexProtocolError, match="acceptance unknown"):
        await second
    await asyncio.wait_for(cancelled.wait(), 1)
    with pytest.raises(CodexProtocolError, match="acceptance unknown"):
        await following
    await rpc.close()
    assert rpc.reader.done()
    assert not rpc.pending
    assert not rpc.handlers


async def test_dirty_checkpoint_never_launches_or_restores():
    engine = codex_engine(
        ToolRegistry(),
        session=CodexSession(
            auth=auth("openrouter"),
            engine_state={"provider_id": "openrouter", "codex_dirty": True},
        ),
    )
    with pytest.raises(RuntimeError, match="fork or start"):
        await engine.run(
            "Continue",
            "build",
            "openrouter/test/model",
            "build",
            RunOptions(session_id=str(uuid.uuid4())),
        )


@pytest.mark.parametrize(
    "path",
    [
        "../auth.json",
        "/root/state_5.sqlite",
        "sessions/../../auth.json",
        "config.toml",
        "logs_2.sqlite",
        "auth.json",
        "memories_v2/../../auth.json",
        "memories_v2/.git/config",
        "memories_v2/auth.json",
        "memories_v2_1.sqlite-wal",
    ],
)
def test_checkpoint_rejects_traversal_and_unrelated_artifacts(path):
    session = uuid.uuid4()
    record = snapshot(session)
    record["files"][0]["path"] = path
    with pytest.raises(ValueError, match="Unsafe Codex checkpoint path"):
        validate_snapshot(record, home_for(str(session)))


def test_checkpoint_rejects_corruption_duplicate_and_wrong_home():
    session = uuid.uuid4()
    record = snapshot(session)
    bad = copy.deepcopy(record)
    bad["files"][0]["sha256"] = "wrong"
    with pytest.raises(ValueError, match="Corrupt or oversized"):
        validate_snapshot(bad, home_for(str(session)))
    bad = copy.deepcopy(record)
    bad["files"] *= 2
    with pytest.raises(ValueError, match="Unsafe Codex checkpoint path"):
        validate_snapshot(bad, home_for(str(session)))
    with pytest.raises(ValueError, match="different managed home"):
        validate_snapshot(record, home_for(str(uuid.uuid4())))


@pytest.mark.django_db(transaction=True)
def test_encrypted_checkpoint_replacement_and_ownership_fence(harness_workspace):
    from apps.harness.models.engine_runs import HarnessRun, HarnessTranscriptBatch
    from apps.harness.models.sessions import HarnessMessage
    from apps.harness.repositories.sessions import HarnessSessionRepository

    session = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.organization_id,
        model="openrouter/test/model",
    )
    session.harness_id = "codex"
    session.save(update_fields=["harness_id"])
    message = HarnessMessage.objects.create(session=session, role="assistant")
    run = HarnessRun.objects.create(
        session=session,
        assistant_message=message,
        organization_id=session.organization_id,
        harness_id="codex",
    )
    external = str(uuid.uuid4())
    store = CodexSessionStore(
        session_id=session.id, run_id=run.id, owner_token=run.owner_token
    )
    record = snapshot(session.id)
    generation = ""
    for _ in range(3):
        generation = str(uuid.uuid4())
        async_to_sync(store.save)(external, generation, record)
    assert HarnessTranscriptBatch.objects.filter(session=session).count() == 1
    row = HarnessTranscriptBatch.objects.get(session=session)
    assert "session_meta" not in row.payload_encrypted
    assert (
        async_to_sync(store.load)(external, home_for(str(session.id)))["generation"]
        == generation
    )
    run.owner_token = uuid.uuid4()
    run.save(update_fields=["owner_token"])
    with pytest.raises(RuntimeError, match="ownership superseded"):
        async_to_sync(store.save)(external, str(uuid.uuid4()), record)
    assert HarnessTranscriptBatch.objects.filter(session=session).count() == 1
