"""Every engine refuses explore agents the same tools, named once."""

from __future__ import annotations

import pytest

from apps.harness.engines.claude import hooks
from apps.harness.engines.codex import tools as codex_tools
from apps.harness.permissions.vocabulary import (
    DELEGATION_TOOLS,
    EXPLORE_DENIED_REGISTRY_PREFIXES,
    EXPLORE_DENIED_REGISTRY_TOOLS,
    EXPLORE_FILE_TOOLS,
)


@pytest.mark.parametrize(
    ("claude_tool", "registry_tool"),
    [
        ("Write", "write"),
        ("Edit", "edit"),
        ("NotebookEdit", "edit"),
        ("Task", "task"),
        ("Agent", "task"),
    ],
)
def test_claude_and_codex_refuse_explore_agents_the_same_tools(
    claude_tool: str, registry_tool: str
) -> None:
    assert claude_tool in hooks._EXPLORE_DENIED
    assert registry_tool in EXPLORE_DENIED_REGISTRY_TOOLS
    assert not codex_tools._explore_permits(registry_tool, {})


def test_the_claude_explore_refusals_are_file_changes_and_delegation() -> None:
    assert hooks._EXPLORE_DENIED == EXPLORE_FILE_TOOLS | DELEGATION_TOOLS


@pytest.mark.parametrize("prefix", EXPLORE_DENIED_REGISTRY_PREFIXES)
def test_whole_tool_families_stay_closed_to_explore_agents(prefix: str) -> None:
    assert not codex_tools._explore_permits(f"{prefix}anything", {})
    assert codex_tools._explore_permits("read", {})
