"""Claude Code plugins become plugin editor values (no network)."""

from __future__ import annotations

import json

import pytest

from apps.plugins.services import plugin_imports
from apps.plugins.services.plugin_imports import import_claude_plugin
from apps.plugins.services.skill_imports import GitSource, SkillImportError, Tree

COMMIT = "c" * 40
SKILL = b"---\nname: notes\ndescription: Take notes.\n---\nWrite them down.\n"


def _json(value: object) -> tuple[bytes, bool]:
    return json.dumps(value).encode(), False


def _plugin(**manifest: object) -> dict[str, tuple[bytes, bool]]:
    return {
        ".claude-plugin/plugin.json": _json({"name": "Notes", **manifest}),
        "skills/notes/SKILL.md": (SKILL, False),
        "skills/notes/scripts/run.sh": (b"#!/bin/sh\necho hi\n", True),
    }


@pytest.fixture
def repositories(monkeypatch: pytest.MonkeyPatch) -> dict[str, Tree]:
    """Repositories by ``owner/repo`` that the import downloads."""
    found: dict[str, Tree] = {}

    def download(source: GitSource) -> Tree:
        tree = found.get(f"{source.owner}/{source.repo}")
        if tree is None:
            raise SkillImportError("Repository or branch not found")
        return tree

    monkeypatch.setattr(plugin_imports, "download_repository", download)
    return found


def test_a_plugin_brings_skills_commands_settings_servers_and_setup(
    repositories: dict[str, Tree],
):
    files = _plugin(
        description="Notes everywhere.",
        homepage="https://notes.example",
        category="productivity",
        userConfig={
            "workspace": {"title": "Workspace", "description": "Which one"},
            "verbose": {"type": "boolean", "default": True},
            "api_token": {"sensitive": True},
        },
        hooks="./hooks/hooks.json",
    )
    files["commands/tasks/plan.md"] = (
        b"---\ndescription: Plan a task\n---\nPlan $ARGUMENTS.\n",
        False,
    )
    files[".mcp.json"] = _json(
        {
            "mcpServers": {
                "notes": {
                    "type": "http",
                    "url": "https://mcp.notes.example/${user_config.workspace}",
                    "headers": {"Authorization": "Bearer ${user_config.api_token}"},
                },
                "local": {"command": "${CLAUDE_PLUGIN_ROOT}/server.js"},
            }
        }
    )
    files["bin/notes-cli"] = (b"#!/bin/sh\necho notes\n", True)
    repositories["acme/notes"] = Tree(files=files, commit=COMMIT)

    result = import_claude_plugin("acme/notes")

    assert (result.name, result.description, result.category) == (
        "Notes",
        "Notes everywhere.",
        "productivity",
    )
    assert result.website_url == "https://notes.example"
    assert result.repository_url == "https://github.com/acme/notes"
    notes, plan = result.skills
    assert notes.source_url == (
        f"https://github.com/acme/notes/tree/{COMMIT}/skills/notes"
    )
    assert [file.path for file in notes.files] == ["scripts/run.sh"]
    assert (plan.name, plan.description) == ("tasks-plan", "Plan a task")
    assert [(s["key"], s["type"], s["default"]) for s in result.settings] == [
        ("workspace", "text", ""),
        ("verbose", "boolean", "true"),
    ]
    assert result.mcp_config == {
        "mcpServers": {
            "notes": {
                "type": "http",
                "url": "https://mcp.notes.example/{{setting.workspace}}",
                "headers": {"Authorization": "Bearer ${API_TOKEN}"},
            }
        }
    }
    assert 'dest="$HOME/.local/bin"' in result.setup_script_linux
    assert 'chmod +x "$dest"/notes-cli' in result.setup_script_linux
    assert any("runs files of the plugin itself" in n for n in result.notices)
    assert any("command(s) became skills" in n for n in result.notices)
    assert any("Hooks are not imported" in n for n in result.notices)


def test_a_marketplace_entry_is_picked_by_name(repositories: dict[str, Tree]):
    repositories["acme/market"] = Tree(
        files={
            ".claude-plugin/marketplace.json": _json(
                {
                    "plugins": [
                        {"name": "notes", "source": "./plugins/notes"},
                        {"name": "other", "source": "./plugins/other"},
                    ]
                }
            ),
            "plugins/notes/skills/notes/SKILL.md": (SKILL, False),
            "plugins/notes/.mcp.json": _json(
                {"notes": {"command": "npx", "args": ["-y", "notes-mcp@1.0.0"]}}
            ),
        },
        commit=COMMIT,
    )

    result = import_claude_plugin("acme/market/notes")

    assert result.name == "notes"
    assert [skill.name for skill in result.skills] == ["notes"]
    assert result.mcp_config == {
        "mcpServers": {"notes": {"command": "npx", "args": ["-y", "notes-mcp@1.0.0"]}}
    }


def test_a_marketplace_with_several_plugins_needs_a_name(
    repositories: dict[str, Tree],
):
    repositories["acme/market"] = Tree(
        files={
            ".claude-plugin/marketplace.json": _json(
                {"plugins": [{"name": "a", "source": "./a"}, {"name": "b"}]}
            )
        }
    )

    with pytest.raises(SkillImportError, match=r"several plugins.*Plugins: a, b"):
        import_claude_plugin("acme/market")
    with pytest.raises(SkillImportError, match="no plugin named 'zzz'"):
        import_claude_plugin("acme/market/zzz")


def test_an_entry_in_another_repository_is_followed_once(
    repositories: dict[str, Tree],
):
    repositories["acme/market"] = Tree(
        files={
            ".claude-plugin/marketplace.json": _json(
                {
                    "plugins": [
                        {
                            "name": "notes",
                            "category": "monitoring",
                            "source": {
                                "source": "url",
                                "url": "https://github.com/vendor/notes.git",
                                "sha": COMMIT,
                            },
                        }
                    ]
                }
            )
        }
    )
    repositories["vendor/notes"] = Tree(files=_plugin(), commit=COMMIT)

    result = import_claude_plugin("acme/market")

    assert (result.name, result.category) == ("Notes", "monitoring")
    assert result.skills[0].source_url.startswith("https://github.com/vendor/notes/")


def test_an_entry_outside_github_cannot_be_followed(repositories: dict[str, Tree]):
    repositories["acme/market"] = Tree(
        files={
            ".claude-plugin/marketplace.json": _json(
                {
                    "plugins": [
                        {
                            "name": "notes",
                            "source": {"source": "url", "url": "https://git.example/x"},
                        }
                    ]
                }
            )
        }
    )

    with pytest.raises(SkillImportError, match="lives outside GitHub"):
        import_claude_plugin("acme/market")


def test_inline_servers_and_an_empty_plugin(repositories: dict[str, Tree]):
    repositories["acme/inline"] = Tree(
        files={
            ".claude-plugin/plugin.json": _json(
                {
                    "name": "Inline",
                    "skills": ["tools"],
                    "mcpServers": {"x": {"type": "sse", "url": "https://x.example"}},
                }
            )
        }
    )
    repositories["acme/empty"] = Tree(
        files={".claude-plugin/plugin.json": _json({"name": "Empty"})}
    )

    result = import_claude_plugin("acme/inline")
    assert result.mcp_config == {
        "mcpServers": {"x": {"type": "sse", "url": "https://x.example"}}
    }
    assert result.skills == []
    with pytest.raises(SkillImportError, match="no skills, commands or MCP servers"):
        import_claude_plugin("acme/empty")


def test_large_bin_folders_and_broken_manifests(repositories: dict[str, Tree]):
    files = _plugin(mcpServers="./servers.json")
    files["servers.json"] = _json({"mcpServers": {}})
    files["bin/big"] = (b"x" * (plugin_imports.MAX_BIN_BYTES + 1), True)
    repositories["acme/big"] = Tree(files=files)
    repositories["acme/broken"] = Tree(
        files={".claude-plugin/plugin.json": (b"{not json", False)}
    )

    result = import_claude_plugin("acme/big")

    assert result.setup_script_linux == ""
    assert any("bin/ is too large" in notice for notice in result.notices)
    with pytest.raises(SkillImportError, match="not valid JSON"):
        import_claude_plugin("acme/broken")
    repositories["acme/none"] = Tree(files={"README.md": (b"x", False)})
    with pytest.raises(SkillImportError, match="No Claude Code plugin"):
        import_claude_plugin("acme/none")
