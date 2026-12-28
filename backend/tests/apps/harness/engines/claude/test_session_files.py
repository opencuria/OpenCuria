"""Tests for Claude CLI provisioning, session directories and transcript restore."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping

import pytest
from claude_agent_sdk.types import (
    SessionKey,
    SessionListSubkeysKey,
    SessionStore,
    SessionStoreEntry,
)
from typing_extensions import override

from apps.harness.access.base import RuntimeArtifactDamagedError
from apps.harness.contracts.engine import RunOptions
from apps.harness.contracts.handover import PauseLevel
from apps.harness.engines.catalog import (
    CLAUDE_CODE_CLI_VERSION,
)
from apps.harness.engines.claude import handover, session_files
from apps.harness.engines.claude.engine import ClaudeEngine, ClaudeSession
from apps.harness.engines.claude.errors import ClaudeTranscriptError
from apps.harness.tools import default_tool_registry
from tests.apps.harness.engines.claude.bridge_fixtures import continued
from tests.apps.harness.engines.claude.claude_fixtures import (
    FixtureSessionStore,
)
from tests.apps.harness.support.fakes import FakeAccessor


async def test_missing_resume_transcript_fails_without_fresh_or_local_fallback() -> (
    None
):
    from apps.harness.engines.claude.errors import ClaudeTranscriptError

    external_id = str(uuid.uuid4())
    store = FixtureSessionStore()
    engine = ClaudeEngine(
        tools=default_tool_registry(),
        accessor=FakeAccessor(),
        session=ClaudeSession(external_session_id=external_id, session_store=store),
    )
    engine._project_key = "workspace"
    with pytest.raises(ClaudeTranscriptError, match="Fork this conversation"):
        await engine._restore_transcript(external_id=external_id, config_dir="/unused")
    assert engine.external_session_id == external_id
    assert store.load_calls == [("workspace", external_id, "")]


def test_project_key_follows_the_guest_native_cwd() -> None:
    """Restore and the session mirror bind to the key the guest CLI uses."""
    from claude_agent_sdk import project_key_for_directory

    from apps.harness.access.guest import LINUX_GUEST, WINDOWS_GUEST
    from apps.harness.engines.claude.session_files import claude_project_key

    assert claude_project_key("/workspace", LINUX_GUEST) == (
        project_key_for_directory("/workspace")
    )
    assert claude_project_key("/workspace", WINDOWS_GUEST) == "C--workspace"
    assert claude_project_key("/workspace/my app", WINDOWS_GUEST) == (
        "C--workspace-my-app"
    )
    with pytest.raises(ValueError, match="outside"):
        claude_project_key("/srv", WINDOWS_GUEST)


CLI = "/opt/opencuria/runtimes/claude-agent/{version}/claude"
WORKSPACE = "33333333-3333-3333-3333-333333333333"


def test_session_directories_are_traversal_safe() -> None:
    session = str(uuid.UUID(int=5))
    assert ClaudeEngine._bounded_session_dir(f"  {session.upper()} ") == session
    other = ClaudeEngine._bounded_session_dir("../../etc/passwd")
    digest = hashlib.sha256(b"../../etc/passwd").hexdigest()[:12]
    assert other == f"etc-passwd-{digest}"
    assert ClaudeEngine._bounded_session_dir("///") == (
        f"session-{hashlib.sha256(b'///').hexdigest()[:12]}"
    )
    with pytest.raises(ValueError, match="requires a harness session id"):
        ClaudeEngine._bounded_session_dir("  ")


def test_only_the_pinned_sdk_runs(monkeypatch) -> None:
    assert ClaudeEngine._sdk_version() == session_files.CLAUDE_AGENT_SDK_VERSION
    monkeypatch.setattr(session_files, "sdk_version", "0.0.1")
    with pytest.raises(RuntimeError, match="Claude SDK version mismatch"):
        ClaudeEngine._sdk_version()


def _engine(
    answer: object, workspace_id: str = WORKSPACE
) -> tuple[ClaudeEngine, list[tuple[object, ...]]]:
    asked: list[tuple[object, ...]] = []

    async def ensure(workspace: uuid.UUID, artifact: str, version: str) -> object:
        asked.append((workspace, artifact, version))
        return answer

    engine = ClaudeEngine(
        tools=default_tool_registry(),
        accessor=FakeAccessor(workspace_id),
        session=ClaudeSession(artifact_ensurer=ensure),
    )
    return engine, asked


async def test_the_pinned_cli_is_provisioned_through_the_runner() -> None:
    path = CLI.format(version=CLAUDE_CODE_CLI_VERSION)
    engine, asked = _engine({"ok": True, "path": path})
    assert await engine._ensure_cli() == path
    assert asked == [(uuid.UUID(WORKSPACE), "claude-agent", CLAUDE_CODE_CLI_VERSION)]


@pytest.mark.parametrize(
    ("answer", "workspace_id", "message"),
    [
        ({"ok": True}, "not-a-uuid", "requires a workspace UUID"),
        ({"ok": False, "path": "x"}, WORKSPACE, "provisioning failed"),
        ("ok", WORKSPACE, "provisioning failed"),
        (
            {"ok": True, "path": "/usr/local/bin/claude"},
            WORKSPACE,
            "invalid Claude Code runtime",
        ),
    ],
)
async def test_bad_provisioning_answers_are_refused(
    answer, workspace_id, message
) -> None:
    engine, _ = _engine(answer, workspace_id)
    with pytest.raises(RuntimeError, match=message):
        await engine._ensure_cli()


async def test_accessors_without_runtime_artifacts_cannot_provision() -> None:
    engine = ClaudeEngine(
        tools=default_tool_registry(), accessor=FakeAccessor(WORKSPACE)
    )
    with pytest.raises((RuntimeError, NotImplementedError)):
        await engine._ensure_cli()


async def test_a_damaged_runtime_reaches_the_run_as_its_public_error(
    monkeypatch,
) -> None:
    damaged = RuntimeArtifactDamagedError("claude-agent")

    async def ensure(_artifact_id: str, _version: str) -> object:
        raise damaged

    accessor = FakeAccessor(WORKSPACE)
    monkeypatch.setattr(accessor, "ensure_runtime_artifact", ensure)
    engine = ClaudeEngine(tools=default_tool_registry(), accessor=accessor)

    with pytest.raises(RuntimeArtifactDamagedError) as raised:
        await engine._ensure_cli()

    assert raised.value is damaged


class SubkeyStore(FixtureSessionStore):
    def __init__(self, subkeys: list[str]) -> None:
        super().__init__()
        self.subkeys = subkeys

    @override
    async def list_subkeys(self, key: SessionListSubkeysKey) -> list[str]:
        return self.subkeys


EXTERNAL = str(uuid.UUID(int=8))
KEY = "-workspace"


def _restoring(
    store: SessionStore, monkeypatch
) -> tuple[ClaudeEngine, dict[str, bytes], list[str]]:
    engine = ClaudeEngine(
        tools=default_tool_registry(),
        accessor=FakeAccessor(),
        session=ClaudeSession(external_session_id=EXTERNAL, session_store=store),
    )
    engine._project_key = KEY
    written: dict[str, bytes] = {}
    made: list[str] = []

    async def write(path: str, payload: bytes) -> None:
        written[path] = payload

    async def mkdir(path: str) -> None:
        made.append(path)

    monkeypatch.setattr(engine._runtime_state, "write_managed_file", write)
    monkeypatch.setattr(engine._runtime_state, "ensure_managed_dir", mkdir)
    return engine, written, made


async def _seed(
    store: FixtureSessionStore, subpath: str, *entries: Mapping[str, object]
) -> None:
    key: SessionKey = {"project_key": KEY, "session_id": EXTERNAL}
    if subpath:
        key["subpath"] = subpath
    # Transcript lines are opaque JSON for a session store.
    rows: list[SessionStoreEntry] = json.loads(json.dumps(entries))
    await store.append(key, rows)


async def test_the_transcript_and_subagents_are_restored(monkeypatch) -> None:
    store = SubkeyStore(["subagents/agent-1", "../escape/agent"])
    await _seed(store, "", {"type": "user", "text": "hé"})
    await _seed(
        store,
        "subagents/agent-1",
        {"type": "assistant", "text": "child"},
        {"type": "agent_metadata", "agentType": "old"},
        {"type": "agent_metadata", "agentType": "explore"},
    )
    await _seed(store, "../escape/agent", {"type": "user", "text": "never"})
    store.subkeys.append("subagents/agent-2")
    await _seed(store, "subagents/agent-2", {"type": "agent_metadata", "n": 2})
    engine, written, made = _restoring(store, monkeypatch)
    await engine._restore_transcript(external_id=EXTERNAL, config_dir="/cfg")
    project = f"/cfg/projects/{KEY}"
    assert written[f"{project}/{EXTERNAL}.jsonl"] == (
        '{"type":"user","text":"hé"}\n'.encode()
    )
    child = f"{project}/{EXTERNAL}/subagents"
    assert written[f"{child}/agent-1.jsonl"] == b'{"type":"assistant","text":"child"}\n'
    assert json.loads(written[f"{child}/agent-1.meta.json"]) == {"agentType": "explore"}
    # A subagent without transcript lines keeps only its metadata.
    assert json.loads(written[f"{child}/agent-2.meta.json"]) == {"n": 2}
    assert len(written) == 4
    assert made == [project, child, child]


class BareStore(FixtureSessionStore):
    """A store without the optional subkey listing (the protocol default)."""

    list_subkeys = SessionStore.list_subkeys


async def test_stores_without_subkeys_restore_the_transcript_only(monkeypatch) -> None:
    store = BareStore()
    await _seed(store, "", {"type": "user"})
    engine, written, _ = _restoring(store, monkeypatch)
    await engine._restore_transcript(external_id=EXTERNAL, config_dir="/cfg")
    assert list(written) == [f"/cfg/projects/{KEY}/{EXTERNAL}.jsonl"]


async def test_nothing_to_restore_for_a_new_conversation(monkeypatch) -> None:
    engine, written, made = _restoring(FixtureSessionStore(), monkeypatch)
    await engine._restore_transcript(external_id="", config_dir="/cfg")
    assert (written, made) == ({}, [])


async def test_restore_refuses_unsafe_or_missing_state(monkeypatch) -> None:
    engine = ClaudeEngine(
        tools=default_tool_registry(),
        accessor=FakeAccessor(),
        session=ClaudeSession(external_session_id=EXTERNAL),
    )
    with pytest.raises(ClaudeTranscriptError):
        await engine._restore_transcript(external_id=EXTERNAL, config_dir="/cfg")
    store = FixtureSessionStore()
    await _seed(store, "", {"type": "user"})
    engine, _, _ = _restoring(store, monkeypatch)
    engine._project_key = "../etc"
    with pytest.raises(ValueError, match="unsafe project key"):
        await engine._restore_transcript(external_id=EXTERNAL, config_dir="/cfg")
    empty = FixtureSessionStore()
    await _seed(empty, "")
    engine, written, _ = _restoring(empty, monkeypatch)
    with pytest.raises(ClaudeTranscriptError):
        await engine._restore_transcript(external_id=EXTERNAL, config_dir="/cfg")
    assert written == {}


async def test_malformed_store_answers_are_refused(monkeypatch) -> None:
    store = FixtureSessionStore()
    engine, written, _ = _restoring(store, monkeypatch)

    async def garbage(key: SessionKey) -> object:
        return "not a list"

    monkeypatch.setattr(store, "load", garbage)
    with pytest.raises(TypeError, match="invalid transcript entries"):
        await engine._restore_transcript(external_id=EXTERNAL, config_dir="/cfg")

    async def not_objects(key: SessionKey) -> object:
        return ["text"]

    monkeypatch.setattr(store, "load", not_objects)
    with pytest.raises(TypeError, match="must be an object"):
        await engine._restore_transcript(external_id=EXTERNAL, config_dir="/cfg")
    assert written == {}


@pytest.mark.parametrize("where", ["transcript", "subagent", "metadata"])
async def test_restored_transcripts_are_bounded(monkeypatch, where) -> None:
    monkeypatch.setattr(session_files, "MAX_RESTORED_TRANSCRIPT_BYTES", 60)
    store = SubkeyStore(["subagents/a"])
    await _seed(store, "", {"t": "x" * (60 if where == "transcript" else 10)})
    child = {"t": "y" * (40 if where == "subagent" else 1)}
    metadata = {"type": "agent_metadata", "m": "z" * (40 if where == "metadata" else 1)}
    await _seed(store, "subagents/a", child, metadata)
    engine, _, _ = _restoring(store, monkeypatch)
    with pytest.raises(ClaudeTranscriptError, match="restore limit"):
        await engine._restore_transcript(external_id=EXTERNAL, config_dir="/cfg")


@pytest.mark.parametrize("stays", [True, False])
async def test_what_was_restored_counts_for_the_next_move(monkeypatch, stays) -> None:
    """All of it has to be restored again, the subagents' transcripts as well."""
    store = SubkeyStore(["subagents/a"])
    await _seed(store, "", {"t": "x"})
    await _seed(store, "subagents/a", {"t": "y"}, {"type": "agent_metadata", "n": 1})
    engine, written, _ = _restoring(store, monkeypatch)
    await engine._restore_transcript(external_id=EXTERNAL, config_dir="/cfg")
    size = sum(len(content) for content in written.values())
    monkeypatch.setattr(handover, "MAX_MOVED_TRANSCRIPT_BYTES", size - stays)
    engine._options = RunOptions()
    engine._reset_run_state()
    await engine._restore_transcript(external_id=EXTERNAL, config_dir="/cfg")
    pause = engine._options.pause
    pause.begin()
    pause.request(PauseLevel.ALWAYS)
    pause.end()
    assert engine.safe_point.leaving is not stays


@pytest.mark.parametrize("goes_on", [True, False])
async def test_only_a_turn_that_goes_on_gets_its_deferred_call(
    monkeypatch, goes_on
) -> None:
    """A new message must not carry out what an abandoned turn left open."""
    store = FixtureSessionStore()
    mark = {"type": "hook_deferred_tool", "toolUseID": "a"}
    await _seed(
        store,
        "",
        {"type": "user", "uuid": "1", "parentUuid": None},
        {"type": "attachment", "uuid": "2", "parentUuid": "1", "attachment": mark},
        {"type": "user", "uuid": "3", "parentUuid": "2"},
    )
    engine, written, _ = _restoring(store, monkeypatch)
    if goes_on:
        engine._options = RunOptions()
        engine.external_session_id = ""
        continued(engine)
    await engine._restore_transcript(external_id=EXTERNAL, config_dir="/cfg")
    (transcript,) = written.values()
    rows = [json.loads(line) for line in transcript.splitlines()]
    assert [(row["uuid"], row["parentUuid"]) for row in rows] == (
        [("1", None), ("2", "1"), ("3", "2")] if goes_on else [("1", None), ("3", "1")]
    )
    assert engine._begun_entries == 3
