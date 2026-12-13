"""Tests for loading plugin skills on demand."""

from __future__ import annotations

import pytest

from apps.harness.access.base import MissingAccessor
from apps.harness.tools.base import ToolContext, ToolError
from apps.harness.tools.skill import SkillArgs, SkillCatalog, SkillTool
from apps.plugins.services.runtime_snapshot import SkillEntry

CTX = ToolContext(session_id="s", workspace_id="w", accessor=MissingAccessor("w"))


def _entry(identifier: str, name: str, body: str = "Do it.") -> SkillEntry:
    return SkillEntry(
        identifier=identifier,
        name=name,
        plugin_name="Ops",
        description="",
        body=body,
    )


RELEASE = _entry("release-checklist", "Release checklist", "1. Tag\n2. Push")


async def test_skill_tool_loads_catalog_entries() -> None:
    catalog = SkillCatalog([RELEASE])
    tool = SkillTool(catalog)
    result = await tool.execute({"name": "Release checklist"}, CTX)
    assert result.output.startswith('<skill name="release-checklist" plugin="Ops">')
    assert "1. Tag" in result.output
    with pytest.raises(ToolError, match="Available: release-checklist"):
        await tool.execute({"name": "missing"}, CTX)
    added, removed = catalog.replace([])
    assert (added, removed) == ([], ["release-checklist"])
    assert not catalog


async def test_skill_output_wraps_the_trimmed_body_with_metadata() -> None:
    entry = _entry("deploy", "Deploy", "\n\n  Run make.  \n")
    result = await SkillTool(SkillCatalog([entry])).execute(
        SkillArgs(name="deploy"), CTX
    )
    assert result.output == '<skill name="deploy" plugin="Ops">\nRun make.\n</skill>'
    assert result.metadata == {"skill": "deploy", "plugin": "Ops"}


def test_lookup_by_identifier_or_name_ignores_case_and_spaces() -> None:
    catalog = SkillCatalog([RELEASE, _entry("ops-deploy", "Deploy")])
    assert catalog.get("  RELEASE-CHECKLIST ") is RELEASE
    assert catalog.get("release checklist") is RELEASE
    assert catalog.get("deploy") is not None
    assert catalog.get("") is None
    assert catalog.get("release") is None
    padded = SkillCatalog([_entry("x-1", "  Padded Name ")])
    assert padded.get("padded name") is not None


def test_identifier_wins_over_another_skills_name() -> None:
    by_id = _entry("deploy", "Ship")
    by_name = _entry("ops-deploy", "Deploy")
    assert SkillCatalog([by_name, by_id]).get("deploy") is by_id


def test_replace_reports_added_and_removed_identifiers_sorted() -> None:
    catalog = SkillCatalog([_entry("b", "B"), _entry("a", "A")])
    assert catalog
    assert [entry.identifier for entry in catalog.entries()] == ["b", "a"]
    added, removed = catalog.replace(
        [_entry("c", "C"), _entry("a", "A2"), _entry("d", "D")]
    )
    assert (added, removed) == (["c", "d"], ["b"])
    assert catalog.get("a") is not None
    assert catalog.get("A2") is not None


async def test_unknown_skill_in_an_empty_catalog_names_none() -> None:
    tool = SkillTool(SkillCatalog())
    assert not tool.catalog
    with pytest.raises(ToolError, match=r"Unknown skill 'x'\. Available: none"):
        await tool.execute({"name": "x"}, CTX)


def test_title_is_bounded() -> None:
    tool = SkillTool(SkillCatalog())
    assert tool.title(SkillArgs(name="deploy")) == "Skill deploy"
    assert len(tool.title(SkillArgs(name="x" * 300))) == 120
