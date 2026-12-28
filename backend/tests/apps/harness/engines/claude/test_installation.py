"""Tests for provisioning the pinned Claude CLI in the workspace."""

from __future__ import annotations

import uuid

import pytest

from apps.harness.access.base import RuntimeArtifactDamagedError
from apps.harness.engines.catalog import CLAUDE_CODE_CLI_VERSION
from apps.harness.engines.claude import installation
from apps.harness.engines.claude.engine import ClaudeEngine, ClaudeSession
from apps.harness.tools import default_tool_registry
from tests.apps.harness.support.fakes import FakeAccessor

CLI = "/opt/opencuria/runtimes/claude-agent/{version}/claude"
WORKSPACE = "33333333-3333-3333-3333-333333333333"


def test_only_the_pinned_sdk_runs(monkeypatch) -> None:
    assert ClaudeEngine._sdk_version() == installation.CLAUDE_AGENT_SDK_VERSION
    monkeypatch.setattr(installation, "sdk_version", "0.0.1")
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
