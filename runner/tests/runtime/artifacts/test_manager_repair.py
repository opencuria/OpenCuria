"""The manager logs replaced runtimes and reports the ones it cannot replace."""

from __future__ import annotations

import hashlib
import uuid
from unittest.mock import AsyncMock

import pytest
import structlog

from src.models import WorkspaceInfo
from src.runtime.artifacts.manager import RuntimeArtifactManager
from src.runtime.artifacts.spec import (
    GUEST_EXIT_DAMAGED,
    ArtifactDamagedError,
    ArtifactProvisionError,
)
from tests.runtime.artifacts.claude_fixtures import fake_claude_bytes, fixture_manifest
from tests.runtime.artifacts.codex_fixtures import LocalPackageRuntime
from tests.support.runtime import runtime_of

_FOUND = "ab" * 32


def _canned_installer(runtime, code: int, output: str) -> list[list[str]]:
    """Answer the installer with *code* and *output*; return every command.

    The guest starts without a valid runtime, so verification fails before it.
    """
    commands: list[list[str]] = []

    async def run(_instance: str, command: list[str]) -> tuple[int, str]:
        commands.append(command)
        if "uname" in command[2]:
            return 0, "linux-x64\n"
        if command[3] == "opencuria-artifact-installer":
            return code, output
        installed = any(c[3:4] == ["opencuria-artifact-installer"] for c in commands)
        return (0, "2.1.354\n") if installed else (4, "")

    runtime.commands.side_effect = run
    return commands


@pytest.mark.asyncio
async def test_a_replaced_binary_is_logged_with_both_hashes(setup_manager):
    manager, runtime, _info, _payload, digest = setup_manager
    _canned_installer(runtime, 0, f"invalid hash_mismatch claude {_FOUND}\n2.1.354\n")
    workspace_id = uuid.uuid4()

    with structlog.testing.capture_logs() as logs:
        result = await manager.ensure_runtime_artifact(
            workspace_id, "claude-agent", "2.1.354"
        )

    assert result["ok"] is True
    assert [entry for entry in logs if entry["log_level"] == "warning"] == [
        {
            "event": "runtime_artifact_replaced",
            "log_level": "warning",
            "workspace_id": str(workspace_id),
            "artifact_id": "claude-agent",
            "version": "2.1.354",
            "platform": "linux-x64",
            "reason": "hash_mismatch",
            "file": "claude",
            "expected_sha256": digest,
            "found_sha256": _FOUND,
        }
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("output", "reported"),
    [
        (f"invalid hash_mismatch claude {_FOUND}\n", {"reason": "hash_mismatch"}),
        ("", {}),
    ],
)
async def test_an_unreplaceable_binary_raises_the_damaged_error(
    setup_manager, output, reported
):
    manager, runtime, _info, _payload, _digest = setup_manager
    commands = _canned_installer(runtime, GUEST_EXIT_DAMAGED, output)

    with (
        structlog.testing.capture_logs() as logs,
        pytest.raises(ArtifactDamagedError, match="damaged"),
    ):
        await manager.ensure_runtime_artifact(uuid.uuid4(), "claude-agent", "2.1.354")

    (failed,) = [entry for entry in logs if entry["log_level"] == "warning"]
    assert failed["event"] == "runtime_artifact_replace_failed"
    assert failed.items() >= reported.items()
    assert ("reason" in failed) == bool(reported)
    # The upload is removed and verification never runs after the failure.
    assert [c[3].removeprefix("opencuria-artifact-") for c in commands[1:]] == [
        "verify",
        "installer",
        "cleanup",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "report",
    [
        f"invalid unknown_reason claude {_FOUND}",
        f"invalid hash_mismatch /etc/shadow {_FOUND}",
        "invalid hash_mismatch claude SECRET-TOKEN",
        f"invalid hash_mismatch claude {_FOUND} extra",
    ],
)
async def test_an_unexpected_report_is_a_plain_provisioning_failure(
    setup_manager, report
):
    manager, runtime, _info, _payload, _digest = setup_manager
    _canned_installer(runtime, 0, report + "\n2.1.354\n")

    with (
        structlog.testing.capture_logs() as logs,
        pytest.raises(ArtifactProvisionError) as failure,
    ):
        await manager.ensure_runtime_artifact(uuid.uuid4(), "claude-agent", "2.1.354")

    assert not isinstance(failure.value, ArtifactDamagedError)
    assert "SECRET" not in str(logs)
    assert "/etc/shadow" not in str(logs)
    assert not any(
        entry["event"]
        in {"runtime_artifact_replaced", "runtime_artifact_replace_failed"}
        for entry in logs
    )


@pytest.mark.asyncio
async def test_a_flipped_bit_in_an_installed_binary_is_replaced_on_the_next_ensure(
    tmp_path, monkeypatch
):
    """The real installer and verifier run against a local guest directory."""
    payload = fake_claude_bytes(tmp_path / "invocations.log")
    manifest_path, digest = fixture_manifest(tmp_path, payload, monkeypatch)
    runtime = LocalPackageRuntime()
    manager = RuntimeArtifactManager(
        lambda _: WorkspaceInfo(uuid.uuid4(), "local-guest", "running"),
        runtime_of(runtime),
        tmp_path / "runner-state",
        manifest_path=manifest_path,
        guest_runtime_root=str(tmp_path / "guest" / "runtimes"),
    )

    async def download(_url, _size, _digest, destination):
        destination.write_bytes(payload)

    manager._download = AsyncMock(side_effect=download)
    workspace_id = uuid.uuid4()
    result = await manager.ensure_runtime_artifact(
        workspace_id, "claude-agent", "2.1.354"
    )
    installed = tmp_path / "guest" / "runtimes" / "claude-agent" / "2.1.354"
    final = installed / "claude"
    assert result["path"] == str(final)
    final.chmod(0o755)
    damaged = bytearray(final.read_bytes())
    damaged[7] ^= 0x10
    final.write_bytes(bytes(damaged))
    final.chmod(0o555)

    with structlog.testing.capture_logs() as logs:
        assert (
            await manager.ensure_runtime_artifact(
                workspace_id, "claude-agent", "2.1.354"
            )
            == result
        )

    assert hashlib.sha256(final.read_bytes()).hexdigest() == digest
    assert [p.name for p in installed.iterdir()] == ["claude"]
    (replaced,) = [entry for entry in logs if entry["log_level"] == "warning"]
    assert replaced["event"] == "runtime_artifact_replaced"
    assert replaced["expected_sha256"] == digest
    assert replaced["found_sha256"] == hashlib.sha256(damaged).hexdigest()
    assert all(not source.exists() for source in runtime.uploads)
    manager._download.assert_awaited_once()
