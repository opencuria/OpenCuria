"""Regression contracts for shared dispatch, stable tool ceilings and PDF input."""

from __future__ import annotations

import base64
import uuid

import pytest

from apps.harness.contracts.engine import RunOptions
from apps.harness.engines.codex.session_store import CodexSessionStore, home_for
from apps.harness.repositories.engine_transcripts import (
    HarnessEngineRepository,
    OwnedCheckpoint,
)
from apps.harness.tools import default_tool_registry
from tests.apps.harness.engines.codex.codex_fixtures import snapshot


@pytest.mark.django_db(transaction=True)
def test_repository_checkpoint_rollback_closing_and_missing_generation(
    harness_workspace,
    monkeypatch,
) -> None:
    """Atomic repository writes preserve the last generation on encryption failure."""
    from asgiref.sync import async_to_sync

    from apps.harness.models.engine_runs import HarnessRun, HarnessRunStatus
    from apps.harness.models.sessions import HarnessMessage
    from apps.harness.repositories.sessions import HarnessSessionRepository

    session = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.organization_id,
        model="openrouter/test/model",
    )
    run = HarnessRun.objects.create(
        session=session,
        assistant_message=HarnessMessage.objects.create(
            session=session, role="assistant"
        ),
        organization_id=session.organization_id,
        harness_id="codex",
        status=HarnessRunStatus.CLOSING,
    )
    store = CodexSessionStore(
        session_id=session.id, run_id=run.id, owner_token=run.owner_token
    )
    external, generation = str(uuid.uuid4()), str(uuid.uuid4())
    async_to_sync(store.save)(external, generation, snapshot(session.id))

    def fail_encrypt(value):
        raise RuntimeError("encryption unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(
            "apps.harness.repositories.engine_transcripts.encrypt_value", fail_encrypt
        )
        with pytest.raises(RuntimeError, match="encryption unavailable"):
            async_to_sync(store.save)(external, str(uuid.uuid4()), snapshot(session.id))
    assert (
        async_to_sync(store.load)(external, home_for(str(session.id)))["generation"]
        == generation
    )
    with pytest.raises(ValueError, match="badly formed hexadecimal UUID string"):
        HarnessEngineRepository.replace_owned_checkpoint(
            OwnedCheckpoint(
                session_id=session.id,
                run_id=run.id,
                owner_token=run.owner_token,
                external_session_id=external,
                subpath="codex/checkpoint-v1",
                generation="",
                snapshot=snapshot(session.id),
            )
        )
    assert (
        async_to_sync(store.load)(external, home_for(str(session.id)))["generation"]
        == generation
    )


async def test_changed_registry_resumes_with_the_thread_tool_set() -> None:
    """Plugins changed since the thread started never break its next turn.

    The thread keeps the dynamic tools it started with: tools registered
    later are not authorized in it, and the run proceeds to launch (here it
    stops at the missing accessor instead of a fork error).
    """
    from apps.harness.engines.codex.turn import CodexSession
    from tests.apps.harness.engines.codex.codex_fixtures import auth, codex_engine

    engine = codex_engine(
        default_tool_registry(),
        session=CodexSession(
            auth=auth("openrouter"),
            external_session_id=str(uuid.uuid4()),
            engine_state={
                "codex_tools": "old-plugin-schema-fingerprint",
                "codex_dynamic_tools": ["question"],
            },
        ),
    )
    with pytest.raises(NotImplementedError, match="runtime artifacts"):
        await engine.run(
            "Continue",
            "build",
            "openrouter/test/model",
            "build",
            RunOptions(session_id=str(uuid.uuid4())),
        )
    # The process tools are registered now but were not part of the thread's
    # dynamic tools; todowrite is replaced by Codex's own plan.
    assert engine.allowed == {"question"}


async def test_large_checkpoint_restore_respects_runner_write_cap(tmp_path) -> None:
    """A valid >10 MiB serialized checkpoint restores through bounded file RPCs."""
    import hashlib

    from apps.harness.engines.codex.session_store import restore_snapshot
    from tests.apps.harness.engines.codex.codex_fixtures import LocalAccessor

    accessor = LocalAccessor(tmp_path / "workspace")
    uploaded = []
    write = accessor.write_file

    async def bounded_write(path, content, mode=0o644):
        assert len(content) <= 4 * 1024 * 1024
        uploaded.append(len(content))
        await write(path, content, mode)

    accessor.write_file = bounded_write
    session_id = str(uuid.uuid4())
    home = home_for(session_id)
    payload = b'{"type":"event","text":"' + b"a" * (8 * 1024 * 1024) + b'"}\n'
    name = "sessions/2026/10/20/rollout-large.jsonl"
    record = {
        "version": 1,
        "home": home,
        "files": [
            {
                "path": name,
                "data": base64.b64encode(payload).decode(),
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        ],
    }
    await restore_snapshot(accessor, home, record)
    assert len(uploaded) == 3
    assert accessor.path(home + "/" + name).read_bytes() == payload
    assert not list(accessor.path(home).parent.glob("restore*"))
