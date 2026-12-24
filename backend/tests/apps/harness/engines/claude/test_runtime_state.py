"""Tests for Claude managed-file safety and skill plugin reconciliation."""

from __future__ import annotations

import ast
import asyncio
import stat
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from typing_extensions import override

from apps.harness.access.base import WorkspaceByteStream
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.engines.catalog import CLAUDE_AGENT_SDK_VERSION
from apps.harness.engines.claude.runtime_state import (
    _SAFE_WRITE_SCRIPT,
    MAX_MANAGED_FILE_BYTES,
    MAX_SKILL_BODY_BYTES,
    MAX_SKILL_COUNT,
    ClaudeRuntimeState,
    validate_claude_skills,
)
from apps.plugins.services.skill_documents import SkillPackage
from tests.apps.harness.engines.claude.claude_fixtures import LocalProcessStream
from tests.apps.harness.support.fakes import FakeAccessor

_RUNNER_AGENT_ENV = (
    Path(__file__).resolve().parents[6] / "runner/src/runtime/agent_env.py"
)


class _LocalAccessor(FakeAccessor):
    """Minimal accessor driving the real no-follow scripts against tmp_path."""

    def __init__(self) -> None:
        super().__init__("managed-state-test")
        self.commands: list[list[str]] = []
        self.environments: list[dict[str, str] | None] = []

    @override
    async def open_process(self, launch: ProcessStreamLaunch) -> WorkspaceByteStream:
        command, env = launch.command, launch.env
        self.commands.append(list(command))
        self.environments.append(env)
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        return LocalProcessStream(process)


def _runtime(root: Path) -> ClaudeRuntimeState:
    return ClaudeRuntimeState(
        accessor=_LocalAccessor(),
        auth_env={"ANTHROPIC_API_KEY": "not-a-real-secret"},
        root=str(root),
        sdk_version="test",
    )


async def test_managed_write_is_atomic_private_and_does_not_follow_file_symlink(
    tmp_path: Path,
) -> None:
    root = tmp_path / "managed"
    accessor = _LocalAccessor()
    state = ClaudeRuntimeState(
        accessor=accessor,
        auth_env={"ANTHROPIC_API_KEY": "not-a-real-secret"},
        root=str(root),
        sdk_version="test",
    )
    target = root / "session" / "prompt.md"
    outside = tmp_path / "outside"
    outside.write_text("keep me", encoding="utf-8")
    await state.ensure_managed_dir(str(target.parent))
    target.symlink_to(outside)

    await state.write_managed_file(str(target), b"new prompt")

    assert target.read_bytes() == b"new prompt"
    assert not target.is_symlink()
    assert outside.read_text(encoding="utf-8") == "keep me"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert not list(target.parent.glob(".opencuria-*.tmp"))
    write_command = next(
        command for command in accessor.commands if command[2] == _SAFE_WRITE_SCRIPT
    )
    assert write_command[-4:] == [
        str(root),
        str(target),
        "600",
        str(MAX_MANAGED_FILE_BYTES),
    ]
    assert all("new prompt" not in argument for argument in write_command)
    assert accessor.environments
    assert all(env is None for env in accessor.environments)


# Emulates Cygwin (MSYS2 Python of Windows guests): fchmod on a directory
# descriptor fails with EACCES, chmod through the parent works.
_DIRECTORY_FCHMOD_DENIED = """
import os, stat, sys
real_fchmod = os.fchmod
def fchmod(fd, mode):
    if stat.S_ISDIR(os.fstat(fd).st_mode):
        raise PermissionError(13, "Permission denied")
    real_fchmod(fd, mode)
os.fchmod = fchmod
sys.platform = PLATFORM
script = sys.argv[1]
sys.argv = [sys.argv[0], *sys.argv[2:]]
exec(compile(script, "<managed>", "exec"), {"__name__": "__main__"})
"""


class _DirectoryFchmodDeniedAccessor(_LocalAccessor):
    """Run the managed scripts where directory fchmod is denied."""

    def __init__(self, platform: str) -> None:
        super().__init__()
        self.shim = _DIRECTORY_FCHMOD_DENIED.replace("PLATFORM", repr(platform))

    @override
    async def open_process(self, launch: ProcessStreamLaunch) -> WorkspaceByteStream:
        python, flag, script, *args = launch.command
        assert (python, flag) == ("python3", "-c")
        return await super().open_process(
            replace(launch, command=[python, flag, self.shim, script, *args])
        )


async def test_managed_dirs_are_private_on_windows_guests(tmp_path: Path) -> None:
    """Cygwin denies directory fchmod; the mode is set through the parent."""
    root = tmp_path / "managed"
    state = ClaudeRuntimeState(
        accessor=_DirectoryFchmodDeniedAccessor("cygwin"),
        auth_env={"ANTHROPIC_API_KEY": "not-a-real-secret"},
        root=str(root),
        sdk_version="test",
    )
    target = root / "session" / "skills"

    await state.ensure_managed_dir(str(target))

    for directory in (root, root / "session", target):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700


async def test_denied_directory_fchmod_still_fails_outside_cygwin(
    tmp_path: Path,
) -> None:
    """Only Cygwin may fall back; elsewhere a denied chmod stops the run."""
    root = tmp_path / "managed"
    state = ClaudeRuntimeState(
        accessor=_DirectoryFchmodDeniedAccessor("linux"),
        auth_env={"ANTHROPIC_API_KEY": "not-a-real-secret"},
        root=str(root),
        sdk_version="test",
    )

    with pytest.raises(RuntimeError, match="managed workspace operation failed"):
        await state.ensure_managed_dir(str(root / "session"))


async def test_managed_write_over_limit_is_rejected(tmp_path: Path) -> None:
    """Both the backend and the workspace script enforce the managed bound."""
    root = tmp_path / "managed"
    accessor = _LocalAccessor()
    state = ClaudeRuntimeState(
        accessor=accessor,
        auth_env={"ANTHROPIC_API_KEY": "not-a-real-secret"},
        root=str(root),
        sdk_version="test",
    )
    target = root / "session" / "transcript.jsonl"
    await state.ensure_managed_dir(str(target.parent))

    with pytest.raises(ValueError, match="exceeds the size limit"):
        await state.write_managed_file(str(target), b"x" * (MAX_MANAGED_FILE_BYTES + 1))
    assert all(command[2] != _SAFE_WRITE_SCRIPT for command in accessor.commands)
    with pytest.raises(RuntimeError, match="managed workspace operation failed"):
        await state._run_managed_script(
            _SAFE_WRITE_SCRIPT,
            [str(root), str(target), "600", "4"],
            payload=b"12345",
        )
    assert not target.exists()
    assert not list(target.parent.glob(".opencuria-*.tmp"))


async def test_managed_write_rejects_symlinked_ancestor_and_does_not_escape(
    tmp_path: Path,
) -> None:
    root = tmp_path / "managed"
    state = _runtime(root)
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "victim.md"
    victim.write_text("unchanged", encoding="utf-8")
    await state.ensure_managed_dir(str(root / "session"))
    (root / "session" / "linked").symlink_to(outside, target_is_directory=True)

    with pytest.raises(RuntimeError, match="managed workspace operation failed"):
        await state.write_managed_file(
            str(root / "session" / "linked" / "victim.md"), b"overwrite"
        )
    with pytest.raises(RuntimeError, match="managed workspace operation failed"):
        await state.ensure_managed_dir(str(root / "session" / "linked" / "child"))

    assert victim.read_text(encoding="utf-8") == "unchanged"


async def test_managed_path_traversal_is_rejected_before_runner_call(
    tmp_path: Path,
) -> None:
    state = _runtime(tmp_path / "managed")
    with pytest.raises(ValueError, match="escaped"):
        await state.write_managed_file(str(tmp_path / "elsewhere" / "file"), b"x")
    with pytest.raises(ValueError, match="escaped"):
        await state.ensure_managed_dir(str(tmp_path / "managed" / ".." / "other"))


async def test_managed_root_ancestor_symlink_is_rejected(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "managed").mkdir()
    link = tmp_path / "linked-root"
    link.symlink_to(outside, target_is_directory=True)
    state = _runtime(link / "managed")

    with pytest.raises(RuntimeError, match="managed workspace operation failed"):
        await state.ensure_managed_dir(str(link / "managed" / "session"))
    assert list((outside / "managed").iterdir()) == []


async def test_skill_plugin_never_follows_a_planted_symlink(
    tmp_path: Path,
) -> None:
    root = tmp_path / "managed" / "session"
    state = _runtime(tmp_path / "managed")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("leave", encoding="utf-8")
    await state.ensure_managed_dir(str(root))
    await state.write_skills_plugin(str(root), ["Existing skill"])
    plugin = root / "opencuria-skills"
    (plugin / "outside").symlink_to(outside, target_is_directory=True)
    (plugin / "skills" / "opencuria-skill-002").symlink_to(
        outside, target_is_directory=True
    )

    names = await state.write_skills_plugin(
        str(root), ["Replacement skill", "Second skill"]
    )

    assert sorted(names.values()) == ["opencuria-skill-001", "opencuria-skill-002"]
    second = plugin / "skills" / "opencuria-skill-002"
    assert not second.is_symlink()
    assert (second / "SKILL.md").read_text(encoding="utf-8").endswith("Second skill")
    assert sorted(path.name for path in outside.iterdir()) == ["keep.txt"]
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "leave"


async def test_skill_plugin_reconciles_two_to_one_to_zero_without_touching_siblings(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    root = workspace / ".opencuria" / "harness" / "claude" / "session"
    state_root = workspace / ".opencuria" / "harness" / "claude"
    state = _runtime(state_root)
    unrelated = root / "unrelated.txt"
    outside_plugin_state = workspace / ".opencuria" / "computeruse" / "state.json"
    await state.ensure_managed_dir(str(root))
    await state.write_managed_file(str(unrelated), b"keep")
    outside_plugin_state.parent.mkdir(parents=True)
    outside_plugin_state.write_bytes(b"preserve")

    two = await state.write_skills_plugin(str(root), ["First body", "Second body"])
    plugin = root / "opencuria-skills"
    assert len(two) == 2
    assert (plugin / "skills" / "opencuria-skill-002" / "SKILL.md").exists()

    one = await state.write_skills_plugin(str(root), ["Updated first body"])
    assert len(one) == 1
    assert not (plugin / "skills" / "opencuria-skill-002").exists()
    assert (
        (plugin / "skills" / "opencuria-skill-001" / "SKILL.md")
        .read_text(encoding="utf-8")
        .endswith("Updated first body")
    )

    assert await state.write_skills_plugin(str(root), []) == {}
    assert not plugin.exists()
    assert unrelated.read_bytes() == b"keep"
    assert outside_plugin_state.read_bytes() == b"preserve"


async def test_invalid_skill_batch_does_not_remove_existing_plugin(
    tmp_path: Path,
) -> None:
    root = tmp_path / "managed" / "session"
    state = _runtime(tmp_path / "managed")
    await state.ensure_managed_dir(str(root))
    await state.write_skills_plugin(str(root), ["Existing skill"])
    plugin = root / "opencuria-skills"

    with pytest.raises(ValueError, match="size"):
        await state.write_skills_plugin(
            str(root), ["Valid", "x" * (MAX_SKILL_BODY_BYTES + 1)]
        )

    assert (plugin / "skills" / "opencuria-skill-001" / "SKILL.md").exists()


def test_skill_validation_is_shared_and_rejects_entire_batch_before_writes() -> None:
    assert validate_claude_skills(["ok", " "]) == [
        SkillPackage(markdown="ok"),
        SkillPackage(markdown=" "),
    ]
    with pytest.raises(ValueError, match="count"):
        validate_claude_skills(["x"] * (MAX_SKILL_COUNT + 1))
    with pytest.raises(ValueError, match="size"):
        validate_claude_skills(["x" * (MAX_SKILL_BODY_BYTES + 1)])
    with pytest.raises(TypeError, match="text"):
        validate_claude_skills(["ok", Any])
    with pytest.raises(TypeError, match="list"):
        validate_claude_skills("ok")


def test_cli_environment_limits_credentials_and_disables_unscoped_forks(
    tmp_path: Path,
) -> None:
    """Keep scoped credentials and children inside the managed CLI environment."""
    state = _runtime(tmp_path / "managed")
    environment = state.cli_environment(str(tmp_path / "managed/session/config"))
    assert environment["CLAUDE_CODE_FORK_SUBAGENT"] == "0"
    # TodoWrite instead of the CLI's Task tools.
    assert environment["CLAUDE_CODE_ENABLE_TASKS"] == "0"
    # The engine follows the CLI's idle/running states (BackgroundTaskGate).
    assert environment["CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS"] == "1"
    assert environment["ANTHROPIC_API_KEY"] == "not-a-real-secret"
    assert "HOME" not in environment
    assert "PATH" not in environment
    state.auth_env = {"HOME": "/home/agent"}
    with pytest.raises(ValueError, match="blocked"):
        state.cli_environment(str(tmp_path / "managed/session/config"))


def _runner_constant(name: str) -> Any:
    """Read one literal constant of the runner's Claude environment policy."""
    source = _RUNNER_AGENT_ENV.read_text()
    for node in ast.parse(source).body:
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == name
        ):
            value = node.value
            if isinstance(value, ast.Call):  # frozenset({...})
                value = value.args[0]
            return ast.literal_eval(value)
    raise AssertionError(f"{name} not found in the runner's agent_env.py")


def test_cli_environment_is_what_the_runner_accepts(tmp_path: Path) -> None:
    """The runner refuses any other CLI environment, so both must agree."""
    state = _runtime(tmp_path / "managed")
    state.sdk_version = CLAUDE_AGENT_SDK_VERSION
    environment = state.cli_environment(str(tmp_path / "managed/session/config"))
    allowed = set(_runner_constant("_AGENT_ENV_ALLOWLIST"))
    fixed = _runner_constant("_AGENT_FIXED_ENV")
    assert set(environment) <= allowed
    assert {key: environment.get(key) for key in fixed} == fixed
