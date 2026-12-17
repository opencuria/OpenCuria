"""Skill folders, settings, setup and category of a plugin.

Validation and storage the plugin service runs for the parts of a plugin
beyond its MCP servers and credentials.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta

from django.utils import timezone

from apps.plugins.enums import (
    MAX_SETUP_SCRIPT_LENGTH,
    MAX_SETUP_TIMEOUT_SECONDS,
    PLUGIN_CATEGORIES,
)
from apps.plugins.models import PluginSkill
from apps.plugins.repositories.plugin_settings import PluginSettingRepository
from apps.plugins.repositories.plugins import PluginFields
from apps.plugins.repositories.skill_files import (
    PluginSkillFileRepository,
    SkillBlobRepository,
)
from apps.plugins.services.setting_values import (
    SettingFields,
    normalize_settings,
    referenced_keys,
)
from apps.plugins.services.skill_folders import check_folder
from apps.plugins.services.validation import (
    McpServerValues,
    SkillValues,
    is_payload,
)

#: How long uploaded skill files wait for the plugin that uses them.
BLOB_GRACE = timedelta(days=1)


@dataclass(frozen=True)
class PluginSetup:
    """A plugin's setup scripts and time limit; None keeps a stored value."""

    linux: str | None = None
    windows: str | None = None
    timeout_seconds: int | None = None


def plugin_category(value: str) -> str:
    """Return a known category (or ``""``)."""
    category = (value or "").strip()
    if category and category not in {value for value, _ in PLUGIN_CATEGORIES}:
        raise ValueError(f"Unknown plugin category {category!r}")
    return category


def setup_fields(setup: PluginSetup) -> PluginFields:
    """Validate setup scripts and their time limit into the fields to write."""
    fields = PluginFields()
    for name, script in (
        ("setup_script_linux", setup.linux),
        ("setup_script_windows", setup.windows),
    ):
        if script is None:
            continue
        text = script.replace("\r\n", "\n").strip()
        if len(text) > MAX_SETUP_SCRIPT_LENGTH or "\x00" in text:
            raise ValueError(
                f"A setup script holds at most {MAX_SETUP_SCRIPT_LENGTH // 1024} KiB"
            )
        fields[name] = text + "\n" if text else ""
    if setup.timeout_seconds is not None:
        if not 30 <= setup.timeout_seconds <= MAX_SETUP_TIMEOUT_SECONDS:
            raise ValueError(
                f"The setup time limit must be between 30 and "
                f"{MAX_SETUP_TIMEOUT_SECONDS} seconds"
            )
        fields["setup_timeout_seconds"] = setup.timeout_seconds
    return fields


def check_skill_files(skills: list[SkillValues]) -> None:
    """Check every sent skill folder against the rules and the stored blobs."""
    sent = [skill["files"] for skill in skills if "files" in skill]
    sizes = SkillBlobRepository.sizes(f.sha256 for files in sent for f in files)
    for files in sent:
        missing = [f.path for f in files if f.sha256 not in sizes]
        if missing:
            raise ValueError(
                f"Skill file {missing[0]!r} is not stored; upload or import it again"
            )
        check_folder((f.path, sizes[f.sha256]) for f in files)


def check_setting_references(
    mcps: Sequence[McpServerValues], settings: Sequence[SettingFields]
) -> None:
    """Every ``{{setting.KEY}}`` of the servers must name a setting."""
    keys = {setting["key"] for setting in settings}
    for server in mcps:
        values = [
            server["url"],
            *server["args"],
            *server["env"].values(),
            *server["headers"].values(),
        ]
        for value in values:
            unknown = [key for key in referenced_keys(value) if key not in keys]
            if unknown:
                raise ValueError(
                    f"MCP server '{server['name']}' uses the unknown setting "
                    f"'{unknown[0]}'; add it under Settings"
                )
        if server["auth_type"] == "oauth" and referenced_keys(server["url"]):
            raise ValueError("OAuth MCP server URLs cannot use settings")


def plugin_settings(items: Sequence[object]) -> list[SettingFields]:
    """Validate a plugin's setting list as callers send it."""
    return normalize_settings([item if is_payload(item) else {} for item in items])


def write_skill_files(stored: list[PluginSkill], skills: list[SkillValues]) -> None:
    """Replace the files of the skills that were sent with files."""
    by_slug = {skill.slug: skill for skill in stored}
    for values in skills:
        files = values.get("files")
        skill = by_slug.get(values["slug"])
        if files is not None and skill is not None:
            PluginSkillFileRepository.replace_for_skill(skill, files)
    prune_skill_blobs()


def stored_settings(plugin_id: uuid.UUID) -> list[SettingFields]:
    """Return the stored settings of a plugin as validated fields."""
    return [
        SettingFields(
            key=setting.key,
            label=setting.label,
            description=setting.description,
            type=setting.type,
            required=setting.required,
            default=setting.default,
            options=list(setting.options or []),
            position=setting.position,
        )
        for setting in PluginSettingRepository.list_for_plugins([plugin_id])
    ]


def prune_skill_blobs() -> None:
    """Delete stored skill files no skill uses (kept a day for open editors)."""
    SkillBlobRepository.prune_unused(created_before=timezone.now() - BLOB_GRACE)
