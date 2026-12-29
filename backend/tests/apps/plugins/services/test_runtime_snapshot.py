"""The workspace plugin snapshot: skill identifiers, guest variants, secrets."""

from __future__ import annotations

import uuid
from dataclasses import replace

import pytest

from apps.plugins.services.runtime_snapshot import (
    EffectivePluginSnapshot,
    McpServerGuestOverride,
    McpServerUnavailableError,
    PluginMcpServerSnapshot,
    PluginSkillSnapshot,
    PreparedPluginRuntime,
    WorkspacePluginSnapshot,
)
from apps.plugins.services.skill_documents import SkillFileRef, SkillPackage


def _plugin(slug: str, *skills: str) -> EffectivePluginSnapshot:
    """An effective plugin whose skills have the given slugs, in order."""
    return EffectivePluginSnapshot(
        id=uuid.uuid4(),
        name=slug.title(),
        slug=slug,
        description="",
        organization_id=None,
        is_global=True,
        skills=tuple(
            PluginSkillSnapshot(
                id=uuid.uuid4(),
                name=f"{skill} skill",
                slug=skill,
                body=f"Use {skill}.",
                position=position,
                description=f"About {skill}",
            )
            for position, skill in enumerate(skills)
        ),
    )


def _identifiers(*plugins: EffectivePluginSnapshot) -> list[str]:
    snapshot = WorkspacePluginSnapshot(
        workspace_id=uuid.uuid4(), organization_id=uuid.uuid4(), plugins=plugins
    )
    return [entry.identifier for entry in snapshot.skill_entries]


def test_unique_skill_slugs_are_the_identifiers_in_plugin_order() -> None:
    assert _identifiers(
        _plugin("git", "review", "Commit Style"), _plugin("db", "sql")
    ) == [
        "review",
        "commit-style",
        "sql",
    ]


def test_a_slug_shared_by_plugins_is_prefixed_with_each_plugin_slug() -> None:
    assert _identifiers(
        _plugin("mine", "review", "lint"), _plugin("team", "review")
    ) == [
        "mine-review",
        "lint",
        "team-review",
    ]


def test_remaining_clashes_are_numbered_from_two() -> None:
    # "c" is shared, so it becomes "a-b-c" in plugin "a-b", which the first
    # plugin's own skill already uses.
    plugins = (_plugin("z", "a-b-c"), _plugin("a-b", "c"), _plugin("x", "c"))

    assert _identifiers(*plugins) == ["a-b-c", "a-b-c-2", "x-c"]


def test_numbered_identifiers_stay_within_the_skill_name_limit() -> None:
    taken = "q-" + "s" * 62
    plugins = (_plugin("z", taken), _plugin("q", "s" * 62), _plugin("r", "s" * 62))

    assert _identifiers(*plugins) == [taken, "q-" + "s" * 56 + "-2", "r-" + "s" * 62]


def test_a_duplicate_within_one_plugin_is_numbered() -> None:
    assert _identifiers(_plugin("solo", "guide", "guide")) == [
        "solo-guide",
        "solo-guide-2",
    ]


def test_skill_documents_carry_the_unique_identifier_and_description() -> None:
    script = SkillFileRef("scripts/run.sh", "a" * 64, 12, executable=True)
    mine = _plugin("mine", "review")
    with_files = replace(mine, skills=(replace(mine.skills[0], files=(script,)),))
    snapshot = WorkspacePluginSnapshot(
        workspace_id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        plugins=(with_files, _plugin("team", "review")),
    )

    # Each skill is a folder: its SKILL.md and its supporting files.
    assert snapshot.plugin_skills == [
        SkillPackage(
            '---\nname: mine-review\ndescription: "About review"\n---\n\nUse review.\n',
            files=(script,),
        ),
        SkillPackage(
            '---\nname: team-review\ndescription: "About review"\n---\n\nUse review.\n'
        ),
    ]
    assert snapshot.skill_entries[1].plugin_name == "Team"
    assert snapshot.skill_entries[1].name == "review skill"


def _server(**overrides: McpServerGuestOverride) -> PluginMcpServerSnapshot:
    return PluginMcpServerSnapshot(
        id=uuid.uuid4(),
        name="Browser",
        slug="browser",
        transport="stdio",
        command="npx",
        args=("browser-mcp", "--headless"),
        guest_overrides=overrides,
    )


def test_a_server_without_an_override_runs_unchanged_on_any_guest() -> None:
    server = _server(windows=McpServerGuestOverride(args=("--win",)))

    assert server.runs_on("linux")
    assert server.for_guest("linux") is server


def test_a_guest_override_replaces_the_arguments_and_resolves_once() -> None:
    server = _server(
        windows=McpServerGuestOverride(args=("browser-mcp", "--channel=msedge")),
        macos=McpServerGuestOverride(),
    )

    windows = server.for_guest("windows")
    macos = server.for_guest("macos")

    assert server.runs_on("windows")
    assert windows.args == ("browser-mcp", "--channel=msedge")
    assert windows.guest_overrides == {}
    assert (windows.command, windows.slug) == ("npx", "browser")
    assert macos.args == server.args
    assert macos.guest_overrides == {}


def test_an_unavailable_guest_refuses_the_server_with_its_reason() -> None:
    server = _server(
        windows=McpServerGuestOverride(args=("x",), unavailable="Linux only")
    )

    assert not server.runs_on("windows")
    with pytest.raises(McpServerUnavailableError, match=r"^Linux only$"):
        server.for_guest("windows")


def test_prepared_secrets_are_copied_per_plugin_and_never_shown() -> None:
    plugin_id = uuid.uuid4()
    prepared = PreparedPluginRuntime(
        snapshot=WorkspacePluginSnapshot(
            workspace_id=uuid.uuid4(), organization_id=uuid.uuid4()
        ),
        plaintexts={plugin_id: {"api_key": "top-secret"}},
        oauth_credentials={plugin_id: uuid.uuid4()},
    )

    copy = prepared.plaintexts_for(plugin_id)
    copy["api_key"] = "changed"

    assert prepared.plaintexts_for(plugin_id) == {"api_key": "top-secret"}
    assert prepared.plaintexts_for(uuid.uuid4()) == {}
    assert "top-secret" not in repr(prepared)
    assert str(plugin_id) not in repr(prepared)
