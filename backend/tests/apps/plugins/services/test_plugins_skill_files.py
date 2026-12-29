"""Saving plugins stores skill folders, frontmatter, settings and setup scripts.

Skill ``files`` name blobs uploaded before the save: sent lists replace the
stored files, an omitted ``files`` key keeps them. Unknown blobs and folders
over the limits are refused before anything is written; frontmatter fields
the editor omits keep their stored values. Changing a setup script runs it
again wherever the plugin was set up; only the owner edits a personal plugin.
"""

from __future__ import annotations

import base64
from typing import Any

import pytest

from apps.organizations.models import MembershipRole
from apps.plugins.models import Plugin, PluginSkillFile, WorkspacePluginSetup
from apps.plugins.services import skill_folders
from apps.plugins.services.plugins import (
    PluginChanges,
    PluginComponents,
    PluginDraft,
    PluginEditor,
    PluginService,
    PluginSetup,
)
from apps.plugins.services.skill_store import SkillStoreService
from common.exceptions import NotFoundError
from tests.apps.plugins.personal_fixtures import (
    Caller,
    make_caller,
    make_org,
    make_workspace,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def caller() -> Caller:
    return make_caller(make_org())


@pytest.fixture
def owner(caller: Caller) -> PluginEditor:
    return PluginEditor(caller.org.id, caller.user)


def _upload(data: bytes) -> str:
    """Store a file like the editor's upload endpoint and return its hash."""
    return SkillStoreService().upload(base64.b64encode(data).decode())["sha256"]


def _skill(**extra: Any) -> dict[str, Any]:
    return {"name": "Deploy", "body": "Run the deploy script.", **extra}


def _create(editor: PluginEditor, **components: Any) -> Any:
    return PluginService().create_plugin(
        editor, PluginDraft(name="Deploy tools"), PluginComponents(**components)
    )


def _stored_paths(skill_id: object) -> list[tuple[str, bool]]:
    return list(
        PluginSkillFile.objects.filter(skill_id=skill_id).values_list(
            "path", "executable"
        )
    )


def test_create_stores_skill_files_with_paths_and_modes(owner) -> None:
    script, reference = b"#!/bin/sh\necho deploy\n", b"# API\n"
    script_sha, reference_sha = _upload(script), _upload(reference)

    created = _create(
        owner,
        skills=[
            _skill(
                files=[
                    {
                        "path": "./scripts//run.sh",
                        "sha256": script_sha,
                        "executable": 1,
                    },
                    {"path": "reference/api.md", "sha256": reference_sha.upper()},
                ]
            )
        ],
    )

    skill = created["skills"][0]
    assert skill["files"] == [
        {
            "path": "reference/api.md",
            "sha256": reference_sha,
            "size": len(reference),
            "executable": False,
        },
        {
            "path": "scripts/run.sh",
            "sha256": script_sha,
            "size": len(script),
            "executable": True,
        },
    ]
    assert _stored_paths(skill["id"]) == [
        ("reference/api.md", False),
        ("scripts/run.sh", True),
    ]


def test_update_keeps_files_unless_a_files_list_is_sent(owner) -> None:
    service = PluginService()
    first, second = _upload(b"first"), _upload(b"second")
    created = _create(
        owner,
        skills=[
            _skill(
                files=[
                    {"path": "run.sh", "sha256": first, "executable": True},
                    {"path": "notes.md", "sha256": first},
                ]
            )
        ],
    )
    skill = created["skills"][0]
    kept = {"id": str(skill["id"]), "name": "Deploy", "body": "Changed."}

    unchanged = service.update_plugin(
        created["id"], owner, components=PluginComponents(skills=[kept])
    )
    assert unchanged["skills"][0]["body"] == "Changed."
    assert unchanged["skills"][0]["files"] == skill["files"]

    replaced = service.update_plugin(
        created["id"],
        owner,
        components=PluginComponents(
            skills=[{**kept, "files": [{"path": "run.sh", "sha256": second}]}]
        ),
    )
    assert [
        (f["path"], f["sha256"], f["executable"])
        for f in replaced["skills"][0]["files"]
    ] == [("run.sh", second, False)]

    emptied = service.update_plugin(
        created["id"],
        owner,
        components=PluginComponents(skills=[{**kept, "files": []}]),
    )
    assert emptied["skills"][0]["files"] == []
    assert _stored_paths(skill["id"]) == []


@pytest.mark.parametrize(
    ("draft", "components", "message"),
    [
        pytest.param(
            {},
            {"skills": [_skill(files=[{"path": "a.md", "sha256": "0" * 64}])]},
            "is not stored",
            id="unknown-blob",
        ),
        pytest.param(
            {},
            {"skills": [_skill(files=[{"path": "../a.md", "sha256": "0" * 64}])]},
            "is not allowed",
            id="path-escapes-folder",
        ),
        pytest.param(
            {},
            {"skills": [_skill(source_url="http://example.test/skill")]},
            "HTTPS URL",
            id="plain-http-source",
        ),
        pytest.param(
            {"category": "gardening"}, {}, "Unknown plugin category", id="category"
        ),
        pytest.param(
            {"setup": PluginSetup(linux="echo", timeout_seconds=10)},
            {},
            "between 30 and",
            id="setup-time-limit",
        ),
        pytest.param(
            {"setup": PluginSetup(linux="x" * (64 * 1024 + 1))},
            {},
            "at most 64 KiB",
            id="setup-script-size",
        ),
        pytest.param(
            {},
            {"settings": [{"key": "1st"}]},
            "must start with a letter",
            id="setting-key",
        ),
        pytest.param(
            {},
            {
                "mcp_servers": [
                    {"name": "T", "command": "t", "args": ["{{setting.nope}}"]}
                ]
            },
            "unknown setting 'nope'",
            id="unknown-setting-reference",
        ),
    ],
)
def test_create_refuses_invalid_plugins_before_writing(
    owner, draft: dict[str, Any], components: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        PluginService().create_plugin(
            owner,
            PluginDraft(name="Broken", **draft),
            PluginComponents(**components),
        )
    assert not Plugin.objects.filter(owner_id=owner.user.id).exists()


@pytest.mark.parametrize(
    ("limits", "files", "message"),
    [
        ({"MAX_SKILL_FILES": 1}, [("a.md", b"a"), ("b.md", b"b")], "at most 1 files"),
        ({"MAX_SKILL_FILE_BYTES": 3}, [("a.md", b"alpha")], "is larger than"),
        (
            {"MAX_SKILL_FOLDER_BYTES": 5},
            [("a.md", b"abc"), ("b.md", b"def")],
            "files hold at most",
        ),
        ({}, [("Notes.md", b"a"), ("notes.md", b"b")], "appears twice"),
        ({}, [("SKILL.md", b"a")], "is the skill's instructions"),
        ({}, [("docs", b"a"), ("docs/inner.md", b"b")], "lies inside the file"),
    ],
)
def test_update_refuses_folders_over_the_limits(
    owner,
    monkeypatch: pytest.MonkeyPatch,
    limits: dict[str, int],
    files: list[tuple[str, bytes]],
    message: str,
) -> None:
    kept = _upload(b"kept")
    created = _create(owner, skills=[_skill(files=[{"path": "k.md", "sha256": kept}])])
    skill = created["skills"][0]
    sent = [{"path": path, "sha256": _upload(data)} for path, data in files]
    for name, value in limits.items():
        monkeypatch.setattr(skill_folders, name, value)

    with pytest.raises(skill_folders.SkillFolderError, match=message):
        PluginService().update_plugin(
            created["id"],
            owner,
            components=PluginComponents(
                skills=[{"id": str(skill["id"]), **_skill(files=sent)}]
            ),
        )
    assert _stored_paths(skill["id"]) == [("k.md", False)]


def test_frontmatter_fields_are_stored_and_kept_when_omitted(owner) -> None:
    service = PluginService()
    created = _create(
        owner,
        skills=[
            _skill(
                license="MIT",
                compatibility="Needs   uv",
                metadata={" author ": " Acme "},
                allowed_tools="Bash(git:*)",
                source_url="https://github.com/acme/skills/tree/main/deploy",
            ),
            {
                "body": "---\nname: pasted\ndescription: Use it\nlicense: Apache-2.0\n"
                "allowed-tools: Read\n---\n# Pasted\n\nText",
            },
        ],
    )
    deploy, pasted = created["skills"]
    frontmatter = (
        "license",
        "compatibility",
        "metadata",
        "allowed_tools",
        "source_url",
    )
    assert [deploy[key] for key in frontmatter] == [
        "MIT",
        "Needs uv",
        {"author": "Acme"},
        "Bash(git:*)",
        "https://github.com/acme/skills/tree/main/deploy",
    ]
    assert (pasted["name"], pasted["license"], pasted["allowed_tools"]) == (
        "pasted",
        "Apache-2.0",
        "Read",
    )
    assert pasted["body"] == "# Pasted\n\nText"

    updated = service.update_plugin(
        created["id"],
        owner,
        components=PluginComponents(
            skills=[
                {"id": str(deploy["id"]), **_skill(body="New body.", license="")},
                {"id": str(pasted["id"]), "name": "pasted", "body": "Plain now."},
            ]
        ),
    )
    deploy_after, pasted_after = updated["skills"]
    assert deploy_after["license"] == ""
    assert [deploy_after[key] for key in frontmatter[1:]] == [
        deploy[key] for key in frontmatter[1:]
    ]
    assert (pasted_after["license"], pasted_after["allowed_tools"]) == (
        "Apache-2.0",
        "Read",
    )


def test_settings_setup_scripts_and_category_are_stored(owner) -> None:
    service = PluginService()
    created = service.create_plugin(
        owner,
        PluginDraft(
            name="Wiki",
            category="documents",
            setup=PluginSetup(
                linux="  apt-get install -y jq\r\n", windows="   ", timeout_seconds=120
            ),
        ),
        PluginComponents(
            settings=[
                {"key": "Site-Name", "label": "Site", "required": True},
                {"key": "region", "type": "select", "options": ["eu", "us"]},
                {"key": "verbose", "type": "boolean"},
            ],
            mcp_servers=[
                {
                    "name": "Wiki",
                    "command": "wiki-mcp",
                    "args": ["{{setting.site_name}}"],
                }
            ],
        ),
    )

    assert created["category"] == "documents"
    assert (
        created["has_setup"],
        created["setup_script_linux"],
        created["setup_script_windows"],
        created["setup_timeout_seconds"],
    ) == (True, "apt-get install -y jq\n", "", 120)
    site, region, verbose = created["settings"]
    assert site == {
        "key": "site_name",
        "label": "Site",
        "description": "",
        "type": "text",
        "required": True,
        "default": "",
        "options": [],
    }
    assert (region["options"], region["default"]) == (["eu", "us"], "")
    assert (verbose["label"], verbose["default"]) == ("verbose", "false")
    assert created["mcp_servers"][0]["args"] == ["{{setting.site_name}}"]

    renamed = service.update_plugin(
        created["id"], owner, PluginChanges(name="Wiki 2", category="")
    )
    assert [s["key"] for s in renamed["settings"]] == ["site_name", "region", "verbose"]
    assert (renamed["category"], renamed["setup_script_linux"]) == (
        "",
        "apt-get install -y jq\n",
    )
    with pytest.raises(ValueError, match="unknown setting 'site_name'"):
        service.update_plugin(
            created["id"], owner, components=PluginComponents(settings=[])
        )


def test_changed_setup_script_runs_again_where_it_was_set_up(caller, owner) -> None:
    service = PluginService()
    created = service.create_plugin(
        owner, PluginDraft(name="Tools", setup=PluginSetup(linux="echo one"))
    )
    setup = WorkspacePluginSetup.objects.create(
        workspace=make_workspace(caller),
        plugin_id=created["id"],
        stamp="done",
        status="ready",
        attempts=2,
    )

    service.update_plugin(created["id"], owner, PluginChanges(description="Same"))
    setup.refresh_from_db()
    assert (setup.status, setup.attempts) == ("ready", 2)

    service.update_plugin(
        created["id"], owner, PluginChanges(setup=PluginSetup(linux="echo two"))
    )
    setup.refresh_from_db()
    assert (setup.status, setup.attempts, setup.stamp) == ("pending", 0, "done")


@pytest.mark.parametrize("role", [MembershipRole.MEMBER, MembershipRole.ADMIN])
def test_only_the_owner_changes_a_personal_plugins_files(
    caller, owner, role: str
) -> None:
    created = _create(
        owner, skills=[_skill(files=[{"path": "a.md", "sha256": _upload(b"a")}])]
    )
    skill = created["skills"][0]
    other = make_caller(caller.org, role=role)

    with pytest.raises(NotFoundError):
        PluginService().update_plugin(
            created["id"],
            PluginEditor(
                caller.org.id, other.user, admin=role == MembershipRole.ADMIN.value
            ),
            components=PluginComponents(
                skills=[{"id": str(skill["id"]), **_skill(files=[])}]
            ),
        )
    assert _stored_paths(skill["id"]) == [("a.md", False)]
