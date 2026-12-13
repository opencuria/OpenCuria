"""Tests for the system-prompt composer (M4)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from apps.harness.access.file_types import FileContent
from apps.harness.access.guest import LINUX_GUEST, WINDOWS_GUEST
from apps.harness.agents.definitions import get_agent
from apps.harness.prompts.composer import (
    PromptInputs,
    compose_system_prompt,
    load_project_context,
)
from apps.harness.prompts.opencuria import opencuria_context
from apps.harness.providers.base import ToolSchema
from tests.apps.harness.support.fakes import FakeAccessor
from tests.support.rendered_logs import SECRET, rendered_logs


def _tools() -> list[ToolSchema]:
    return [
        ToolSchema(name="read", description="Read a file.", parameters={}),
        ToolSchema(name="bash", description="Run a command.", parameters={}),
    ]


async def test_walk_up_loads_nearest_first() -> None:
    """AGENTS.md files from cwd up to root are all inlined nearest-first."""
    accessor = FakeAccessor(
        files={
            "/workspace/AGENTS.md": b"root rules",
            "/workspace/sub/AGENTS.md": b"sub rules",
        }
    )
    files, truncated = await load_project_context(accessor, "/workspace/sub")
    assert [item.path for item in files] == [
        "/workspace/sub/AGENTS.md",
        "/workspace/AGENTS.md",
    ]
    assert [item.content for item in files] == ["sub rules", "root rules"]
    assert truncated is False


async def test_claude_md_fallback() -> None:
    """CLAUDE.md is used when no AGENTS.md exists at that level."""
    accessor = FakeAccessor(files={"/workspace/CLAUDE.md": b"claude rules"})
    files, _ = await load_project_context(accessor, "/workspace")
    assert [item.path for item in files] == ["/workspace/CLAUDE.md"]


async def test_agents_md_preferred_over_claude_md() -> None:
    """AGENTS.md wins when both exist in the same directory."""
    accessor = FakeAccessor(
        files={
            "/workspace/AGENTS.md": b"agents",
            "/workspace/CLAUDE.md": b"claude",
        }
    )
    files, _ = await load_project_context(accessor, "/workspace/deep/nested")
    assert [item.content for item in files] == ["agents"]


async def test_accessor_errors_are_guarded() -> None:
    """Runner failures during walk-up never break composition."""

    class Exploding(FakeAccessor):
        async def read_file(self, path: str, max_size=None):
            raise RuntimeError("runner down")

    files, _ = await load_project_context(Exploding(files={}), "/workspace")
    assert files == []


@pytest.mark.parametrize(
    "error",
    [FileNotFoundError("gone"), TimeoutError("slow"), ValueError("bad path")],
)
async def test_read_failures_skip_only_their_file(error: Exception) -> None:
    """Missing files, timeouts and rejected paths skip the file, not the walk."""

    class Failing(FakeAccessor):
        async def read_file(self, path: str, max_size=None):
            if path == "/workspace/sub/AGENTS.md":
                raise error
            return await super().read_file(path, max_size)

    accessor = Failing(files={"/workspace/sub/CLAUDE.md": b"claude"})
    files, _ = await load_project_context(accessor, "/workspace/sub")
    assert [item.content for item in files] == ["claude"]


async def test_an_unreadable_context_file_logs_its_error_type_only() -> None:
    accessor = FakeAccessor(files={}, error=RuntimeError(f"runner said {SECRET}"))

    with rendered_logs() as logs:
        files, _ = await load_project_context(accessor, "/workspace")

    assert files == []
    logs.assert_type_only("context_file_unreadable")


async def test_programming_errors_in_the_walk_are_not_swallowed() -> None:
    """Only accessor failures are skipped; a broken accessor fails the run."""

    class Broken(FakeAccessor):
        async def read_file(self, path: str, max_size=None):
            raise TypeError("read_file() got an unexpected keyword argument")

    with pytest.raises(TypeError):
        await load_project_context(Broken(files={}), "/workspace")


async def test_oversized_files_skipped_and_flagged() -> None:
    """Files above the size cap are skipped with truncated=True."""

    class BigFile(FakeAccessor):
        async def read_file(self, path: str, max_size=None):
            return FileContent(content=b"x", truncated=True)

    files, truncated = await load_project_context(BigFile(files={}), "/workspace")
    assert files == []
    assert truncated is True


async def test_max_files_limit() -> None:
    """Only MAX_CONTEXT_FILES files are inlined (nearest-first)."""
    accessor = FakeAccessor(
        files={
            "/workspace/AGENTS.md": b"root",
            "/workspace/a/AGENTS.md": b"a",
            "/workspace/a/b/AGENTS.md": b"b",
            "/workspace/a/b/c/AGENTS.md": b"c",
        }
    )
    files, truncated = await load_project_context(accessor, "/workspace/a/b/c")
    assert len(files) == 3
    assert files[0].path == "/workspace/a/b/c/AGENTS.md"
    assert truncated is True


async def test_composer_sections_and_metadata() -> None:
    """Composer renders agent prompt, context, env, tools, subagents."""
    accessor = FakeAccessor(files={"/workspace/AGENTS.md": b"follow the guide"})
    composed = await compose_system_prompt(
        PromptInputs(
            agent=get_agent("build"),
            mode="build",
            tools=_tools(),
            subagents={"general": "Delegated subtasks."},
            accessor=accessor,
            cwd="/workspace",
            now=datetime(2026, 9, 5, tzinfo=UTC),
        )
    )
    assert "senior software engineer" in composed.system
    assert "follow the guide" in composed.system
    assert composed.sources == ["/workspace/AGENTS.md"]
    assert "2026-09-05" in composed.system
    assert "Working directory: /workspace" in composed.system
    assert "Mode: build" in composed.system
    assert "isolated OpenCuria workspace" in composed.system
    context = opencuria_context(get_agent("build"), LINUX_GUEST)
    assert composed.system.count(context) == 1
    assert "- read: Read a file." in composed.system
    assert "- general: Delegated subtasks." in composed.system
    assert (
        "Independent tool calls in one assistant message run in parallel"
        in composed.system
    )
    assert "Launch independent subagents in one message" in composed.system
    assert "![Screenshot](/workspace/screenshots/result.png)" in composed.system
    assert "actual running UI (not a mock)" in composed.system
    assert composed.truncated is False


@pytest.mark.parametrize("native_tool_contracts", [False, True])
@pytest.mark.parametrize("agent_name", ["explore", "title", "compaction"])
@pytest.mark.parametrize("mode", ["plan", "build"])
async def test_composer_restricted_agents_do_not_get_local_testing_guidance(
    agent_name: str, mode: str, native_tool_contracts: bool
) -> None:
    """Read-only and hidden agents must not be told to mutate the workspace."""
    composed = await compose_system_prompt(
        PromptInputs(
            agent=get_agent(agent_name),
            mode=mode,
            native_tool_contracts=native_tool_contracts,
        )
    )
    assert "starting development servers" not in composed.system
    assert "installing dependencies" not in composed.system
    assert "running migrations" not in composed.system
    if agent_name == "explore":
        assert "read-only research subagent" in composed.system.lower()
        assert "Never edit or write files" in composed.system
    else:
        assert "not on the user's machine" not in composed.system
        assert "OpenCuria chat renders" not in composed.system


async def test_shared_chat_paths_stay_workspace_relative_from_a_subdirectory() -> None:
    """Shell cwd must not change the paths advertised to the chat renderer."""
    composed = await compose_system_prompt(
        PromptInputs(
            agent=get_agent("build"), mode="build", cwd="/workspace/project/backend"
        )
    )
    assert "Working directory: /workspace/project/backend" in composed.system
    assert "Relative chat paths resolve from /workspace" in composed.system
    assert "![Screenshot](/workspace/screenshots/result.png)" in composed.system
    assert composed.system.count("OpenCuria chat renders") == 1


async def test_composer_renders_selected_skills_only_when_provided() -> None:
    """Selected skills render only when provided (empty by default)."""
    base = await compose_system_prompt(
        PromptInputs(agent=get_agent("plan"), mode="plan")
    )
    assert "Skills" not in base.system
    extended = await compose_system_prompt(
        PromptInputs(
            agent=get_agent("plan"),
            mode="plan",
            skills=["python-expert"],
        )
    )
    assert "python-expert" in extended.system


async def test_plan_general_prompt_follows_its_own_agent_permissions() -> None:
    """Delegated general agents do not acquire the root Plan edit restriction."""
    for native_tool_contracts in (False, True):
        composed = await compose_system_prompt(
            PromptInputs(
                agent=get_agent("general"),
                mode="plan",
                native_tool_contracts=native_tool_contracts,
            )
        )
        system = composed.system
        assert "follow the configured agent permissions" in system
        assert "Ask before deliberate source" not in system
        assert "before user approval" not in system
        assert "unclassified mutations" not in system


async def test_plan_explore_prompt_keeps_read_only_restrictions() -> None:
    """Plan never grants Explore the shell/process or general edit freedoms."""
    composed = await compose_system_prompt(
        PromptInputs(
            agent=get_agent("explore"), mode="plan", native_tool_contracts=True
        )
    )
    assert (
        "Plan mode does not relax Explore's read-only restrictions" in composed.system
    )
    assert "Do not edit files, run tests or mutating commands, or delegate" in (
        composed.system
    )


async def test_composer_environment_follows_the_workspace_guest() -> None:
    """Windows workspaces get their platform and context; Linux stays as is."""
    accessor = FakeAccessor()
    linux = await compose_system_prompt(
        PromptInputs(agent=get_agent("build"), mode="build", accessor=accessor)
    )
    assert "Platform: Linux" in linux.system
    accessor.guest = WINDOWS_GUEST
    windows = await compose_system_prompt(
        PromptInputs(agent=get_agent("build"), mode="build", accessor=accessor)
    )
    assert "Platform: Windows 11" in windows.system
    assert "Platform: Linux" not in windows.system
    assert windows.system.count(opencuria_context(get_agent("build"), WINDOWS_GUEST))
    assert "Linux container or VM" not in windows.system


async def test_walk_up_stops_at_the_depth_guard() -> None:
    """A pathologically deep cwd visits at most 33 directories plus the root."""
    read: list[str] = []

    class Recording(FakeAccessor):
        async def read_file(self, path: str, max_size=None):
            read.append(path)
            raise FileNotFoundError(path)

    deep = "/workspace/" + "/".join(["d"] * 40)
    files, truncated = await load_project_context(Recording(files={}), deep)
    assert files == []
    assert not truncated
    assert len(read) == 2 * 34
    assert read[-2:] == ["/workspace/AGENTS.md", "/workspace/CLAUDE.md"]
