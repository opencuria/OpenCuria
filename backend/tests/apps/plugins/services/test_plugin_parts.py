"""Skill files, settings, setup and category of a plugin (plugin_parts)."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from typing import Any, cast

import pytest
from django.utils import timezone

from apps.plugins.enums import MAX_SETUP_SCRIPT_LENGTH, MAX_SETUP_TIMEOUT_SECONDS
from apps.plugins.models import Plugin, PluginSkill, PluginSkillFile, SkillBlob
from apps.plugins.repositories.skill_files import FileRow, SkillBlobRepository
from apps.plugins.services.plugin_parts import (
    BLOB_GRACE,
    PluginSetup,
    check_setting_references,
    check_skill_files,
    plugin_category,
    plugin_settings,
    prune_skill_blobs,
    setup_fields,
    stored_settings,
    write_skill_files,
)
from apps.plugins.services.setting_values import SettingFields, SettingValueError
from apps.plugins.services.validation import McpServerValues, SkillValues
from tests.apps.plugins.personal_fixtures import create_plugin, make_caller, make_org


def _blob(data: bytes) -> str:
    sha = hashlib.sha256(data).hexdigest()
    SkillBlobRepository.store(sha256=sha, data=data)
    return sha


def _skill(slug: str = "guide", **values: Any) -> SkillValues:
    return cast(SkillValues, {"slug": slug, **values})


def _server(**values: Any) -> McpServerValues:
    server: dict[str, Any] = {
        "name": "Tools",
        "url": "",
        "args": [],
        "env": {},
        "headers": {},
        "auth_type": "none",
    }
    server.update(values)
    return cast(McpServerValues, server)


def _setting(key: str) -> SettingFields:
    return plugin_settings([{"key": key}])[0]


def test_a_category_must_be_known():
    assert plugin_category(" monitoring ") == "monitoring"
    assert plugin_category("") == ""
    with pytest.raises(ValueError, match="Unknown plugin category 'games'"):
        plugin_category("games")


def test_setup_scripts_are_normalized_and_bounded():
    fields = setup_fields(
        PluginSetup(linux="apt-get install -y jq\r\n\r\n", windows="  ")
    )

    assert fields == {
        "setup_script_linux": "apt-get install -y jq\n",
        "setup_script_windows": "",
    }
    # None keeps the stored value: nothing to write.
    assert setup_fields(PluginSetup()) == {}
    assert setup_fields(PluginSetup(timeout_seconds=30)) == {
        "setup_timeout_seconds": 30
    }
    with pytest.raises(ValueError, match="at most 64 KiB"):
        setup_fields(PluginSetup(linux="x" * (MAX_SETUP_SCRIPT_LENGTH + 1)))
    with pytest.raises(ValueError, match="at most"):
        setup_fields(PluginSetup(windows="echo\x00"))
    for seconds in (29, MAX_SETUP_TIMEOUT_SECONDS + 1):
        with pytest.raises(ValueError, match="between 30 and"):
            setup_fields(PluginSetup(timeout_seconds=seconds))


@pytest.mark.django_db
def test_sent_skill_files_must_be_stored_and_fit_a_folder():
    sha = _blob(b"#!/bin/sh\necho hi\n")
    stored = [FileRow(path="scripts/run.sh", sha256=sha, executable=True)]

    check_skill_files([_skill(files=stored), _skill("other")])

    missing = [FileRow(path="notes.md", sha256="0" * 64)]
    with pytest.raises(ValueError, match=r"'notes\.md' is not stored"):
        check_skill_files([_skill(files=missing)])
    twice = [FileRow(path="a.md", sha256=sha), FileRow(path="a.md", sha256=sha)]
    with pytest.raises(ValueError, match="appears twice"):
        check_skill_files([_skill(files=twice)])


def test_servers_may_only_use_declared_settings():
    region = _setting("region")
    uses_region = _server(
        url="https://{{setting.region}}.example.test/mcp",
        args=["--region={{setting.region}}"],
        env={"REGION": "{{setting.region}}"},
        headers={"X-Region": "{{setting.region}}"},
    )

    check_setting_references([uses_region], [region])

    with pytest.raises(ValueError, match="uses the unknown setting 'project'"):
        check_setting_references(
            [_server(headers={"X-Project": "{{setting.project}}"})], [region]
        )
    with pytest.raises(ValueError, match="OAuth MCP server URLs cannot use settings"):
        check_setting_references(
            [_server(url="https://{{setting.region}}.x.test", auth_type="oauth")],
            [region],
        )


def test_setting_lists_are_validated_like_the_api_sends_them():
    settings = plugin_settings(
        [{"key": "region", "type": "select", "options": ["eu", "us"]}]
    )

    assert settings[0]["options"] == ["eu", "us"]
    assert settings[0]["label"] == "region"
    # Anything but an object is no setting.
    with pytest.raises(SettingValueError):
        plugin_settings(["region"])


@pytest.mark.django_db
def test_stored_settings_read_back_as_fields():
    org = make_org()
    owner = make_caller(org)
    plugin = create_plugin(
        owner.user,
        org,
        settings=[
            {"key": "region", "label": "Region", "required": True},
            {"key": "verbose", "type": "boolean"},
        ],
    )

    settings = stored_settings(plugin["id"])

    assert [(s["key"], s["label"], s["required"], s["position"]) for s in settings] == [
        ("region", "Region", True, 0),
        ("verbose", "verbose", False, 1),
    ]
    assert settings[1]["default"] == "false"


@pytest.mark.django_db
def test_sent_files_replace_a_skill_folder_and_unused_blobs_go():
    org = make_org()
    owner = make_caller(org)
    plugin = create_plugin(
        owner.user, org, skills=[{"name": "Guide", "body": "Read notes.md."}]
    )
    skill = PluginSkill.objects.get(plugin_id=plugin["id"])
    kept = _blob(b"notes")
    old = _blob(b"old")
    SkillBlob.objects.filter(sha256=old).update(
        created_at=timezone.now() - BLOB_GRACE - timedelta(minutes=1)
    )

    write_skill_files(
        [skill],
        [
            _skill(skill.slug, files=[FileRow(path="notes.md", sha256=kept)]),
            _skill("unknown", files=[FileRow(path="x.md", sha256=kept)]),
        ],
    )

    assert list(
        PluginSkillFile.objects.filter(skill=skill).values_list("path", "blob__sha256")
    ) == [("notes.md", kept)]
    assert SkillBlob.objects.filter(sha256=kept).exists()
    assert not SkillBlob.objects.filter(sha256=old).exists()
    # Skills sent without files keep theirs.
    write_skill_files([skill], [_skill(skill.slug)])
    assert PluginSkillFile.objects.filter(skill=skill).count() == 1
    assert Plugin.objects.filter(id=plugin["id"]).exists()


@pytest.mark.django_db
def test_fresh_unused_blobs_wait_for_their_plugin():
    fresh = _blob(b"just uploaded")

    prune_skill_blobs()

    assert SkillBlob.objects.filter(sha256=fresh).exists()
