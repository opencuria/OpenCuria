"""Store skill files and turn imports into plugin editor drafts.

Uploaded and imported files are stored content-addressed right away, so the
editor saves a plugin with file hashes instead of sending bytes again.
Unused files are pruned a day later (:func:`prune_skill_blobs`).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import uuid
from collections.abc import Iterable
from typing import TypedDict

from apps.plugins.repositories.plugins import PluginSkillRepository
from apps.plugins.repositories.skill_files import (
    PluginSkillFileRepository,
    SkillBlobRepository,
)
from apps.plugins.schemas import SettingPayload, SkillFilePayload
from apps.plugins.services.plugin_imports import PluginImport, import_claude_plugin
from apps.plugins.services.plugin_parts import prune_skill_blobs
from apps.plugins.services.plugins import (
    PluginEditor,
    PluginService,
)
from apps.plugins.services.skill_folders import MAX_SKILL_FILE_BYTES, normalize_path
from apps.plugins.services.skill_imports import (
    MAX_ARCHIVE_BYTES,
    ImportedSkill,
    ImportResult,
    SkillImportError,
    import_from_git,
    import_from_zip,
)
from common.exceptions import NotFoundError


class SkillDraft(TypedDict):
    """An imported skill as the editor receives it (files stored by hash)."""

    name: str
    description: str
    body: str
    license: str
    compatibility: str
    metadata: dict[str, str]
    allowed_tools: str
    source_url: str
    files: list[SkillFilePayload]


class PluginDraftPayload(TypedDict):
    """An imported Claude Code plugin as editor values."""

    name: str
    description: str
    category: str
    website_url: str
    repository_url: str
    skills: list[SkillDraft]
    mcp_config: dict[str, object]
    settings: list[SettingPayload]
    setup_script_linux: str
    notices: list[str]


def decode_base64(text: str, *, limit: int) -> bytes:
    """Decode a base64 upload of at most *limit* bytes.

    Raises:
        SkillImportError: When it is not base64 or too large.
    """
    if len(text) > (limit // 3 + 2) * 4:
        raise SkillImportError("The file is too large")
    try:
        data = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        raise SkillImportError("The file is not base64 encoded") from None
    if len(data) > limit:
        raise SkillImportError("The file is too large")
    return data


class SkillStoreService:
    """Upload skill files, import skills and plugins, read stored files."""

    def __init__(self) -> None:
        self.blobs = SkillBlobRepository

    def upload(self, content_base64: str) -> SkillFilePayload:
        """Store one file's bytes; return its hash and size (path and mode unset)."""
        data = decode_base64(content_base64, limit=MAX_SKILL_FILE_BYTES)
        sha = hashlib.sha256(data).hexdigest()
        prune_skill_blobs()
        self.blobs.store(sha256=sha, data=data)
        return SkillFilePayload(path="", sha256=sha, size=len(data), executable=False)

    def drafts(self, skills: Iterable[ImportedSkill]) -> list[SkillDraft]:
        """Store the files of imported skills and return them as drafts."""
        prune_skill_blobs()
        drafts: list[SkillDraft] = []
        for skill in skills:
            files: list[SkillFilePayload] = []
            for item in skill.files:
                self.blobs.store(sha256=item.sha256, data=item.data)
                files.append(
                    SkillFilePayload(
                        path=item.path,
                        sha256=item.sha256,
                        size=len(item.data),
                        executable=item.executable,
                    )
                )
            drafts.append(
                SkillDraft(
                    name=skill.name,
                    description=skill.description,
                    body=skill.body,
                    license=skill.license,
                    compatibility=skill.compatibility,
                    metadata=dict(skill.metadata),
                    allowed_tools=skill.allowed_tools,
                    source_url=skill.source_url,
                    files=files,
                )
            )
        return drafts

    def import_git(self, source: str) -> tuple[list[SkillDraft], list[str]]:
        """Import the skills of a GitHub or skills.sh source."""
        result: ImportResult = import_from_git(source)
        return self.drafts(result.skills), result.notices

    def import_zip(self, content_base64: str) -> tuple[list[SkillDraft], list[str]]:
        """Import the skills of an uploaded ZIP archive."""
        result = import_from_zip(decode_base64(content_base64, limit=MAX_ARCHIVE_BYTES))
        return self.drafts(result.skills), result.notices

    def import_plugin(self, source: str) -> PluginDraftPayload:
        """Import a Claude Code plugin from GitHub as editor values."""
        imported: PluginImport = import_claude_plugin(source)
        return PluginDraftPayload(
            name=imported.name,
            description=imported.description,
            category=imported.category,
            website_url=imported.website_url,
            repository_url=imported.repository_url,
            skills=self.drafts(imported.skills),
            mcp_config=dict(imported.mcp_config),
            settings=[
                SettingPayload(
                    key=setting["key"],
                    label=setting["label"],
                    description=setting["description"],
                    type=setting["type"],
                    required=setting["required"],
                    default=setting["default"],
                    options=setting["options"],
                )
                for setting in imported.settings
            ],
            setup_script_linux=imported.setup_script_linux,
            notices=imported.notices,
        )

    @staticmethod
    def read_file(
        editor: PluginEditor, plugin_id: uuid.UUID, skill_id: uuid.UUID, path: str
    ) -> bytes:
        """Return a file of a skill of a plugin the caller may see.

        Raises:
            NotFoundError: When the plugin, skill or file is not visible.
        """
        PluginService().get_visible(
            plugin_id, org_id=editor.org_id, user=editor.user, admin=editor.admin
        )
        if (
            not PluginSkillRepository.list_for_plugin(plugin_id)
            .filter(id=skill_id)
            .exists()
        ):
            raise NotFoundError("Skill", str(skill_id))
        try:
            normalized = normalize_path(path)
        except ValueError:
            raise NotFoundError("Skill file", path) from None
        blob = PluginSkillFileRepository.get_blob(skill_id, normalized)
        if blob is None:
            raise NotFoundError("Skill file", path)
        return bytes(blob.data)
