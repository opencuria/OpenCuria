"""Agent Skills inside plugins: SKILL.md parsing, rendering and selection.

Skills only exist as components of plugins. A skill has a name, a
description that tells agents when to use it, and Markdown instructions.
Agents see the name and description of every skill of the plugins enabled
in their workspace and load the instructions on demand (progressive
disclosure). Users can also select skills explicitly for a chat or a
scheduled task; those are always applied in full.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from apps.plugins.models import PluginSkill
from apps.plugins.repositories.plugins import (
    OrgPluginActivationRepository,
    PluginSkillRepository,
)
from apps.plugins.repositories.skill_files import (
    PluginSkillFileRepository,
    SkillBlobRepository,
)
from apps.plugins.services.skill_documents import (
    SkillDocumentLike,
    SkillFileRef,
    SkillPackage,
    render_skill_markdown,
)


class PluginSkillService:
    """Selection and resolution of plugin skills for chats and runs.

    A skill is *usable* by a user in an organization when its plugin is one
    of the user's personal plugins, or a built-in/organization plugin that
    is released for the organization.
    """

    def __init__(self) -> None:
        self.skills = PluginSkillRepository
        self.org_activations = OrgPluginActivationRepository

    def list_usable(
        self, *, user_id: int, organization_id: uuid.UUID
    ) -> list[PluginSkill]:
        """Return the usable skills (with their plugin loaded), ordered."""
        activated = self.org_activations.enabled_plugin_ids(organization_id)
        return list(
            self.skills.list_usable(organization_id, user_id, activated_ids=activated)
        )

    @staticmethod
    def normalize_ids(skill_ids: list[str] | None) -> list[str]:
        """Normalize skill ID strings (deduped, trimmed)."""
        seen: set[str] = set()
        normalized: list[str] = []
        for raw in skill_ids or []:
            value = str(raw).strip()
            if not value or value in seen:
                continue
            seen.add(value)
            normalized.append(value)
        return normalized

    def _usable_by_id(
        self, *, user_id: int, organization_id: uuid.UUID
    ) -> dict[uuid.UUID, PluginSkill]:
        return {
            skill.id: skill
            for skill in self.list_usable(
                user_id=user_id, organization_id=organization_id
            )
        }

    def resolve_bodies(
        self,
        skill_ids: list[str],
        *,
        user_id: int,
        organization_id: uuid.UUID,
    ) -> list[SkillPackage]:
        """Return the selected skills as folders (SKILL.md and files), in order.

        Raises:
            ValueError: When an ID is invalid or the skill is not usable.
        """
        if not skill_ids:
            return []
        parsed: list[uuid.UUID] = []
        for raw in skill_ids:
            try:
                parsed.append(uuid.UUID(str(raw).strip()))
            except ValueError:
                raise ValueError(f"Invalid skill_id: {raw}") from None
        usable = self._usable_by_id(user_id=user_id, organization_id=organization_id)
        missing = [skill_id for skill_id in parsed if skill_id not in usable]
        if missing:
            raise ValueError(f"Skill not found or not accessible: {missing[0]}")
        files: dict[uuid.UUID, list[SkillFileRef]] = {}
        for stored in PluginSkillFileRepository.list_for_skills(parsed):
            files.setdefault(stored.skill_id, []).append(
                SkillFileRef(
                    path=stored.path,
                    sha256=stored.sha256,
                    size=stored.size,
                    executable=stored.executable,
                )
            )
        return [
            SkillPackage(
                markdown=render_skill_markdown(
                    identifier=usable[skill_id].slug,
                    description=usable[skill_id].description,
                    body=usable[skill_id].body,
                ),
                files=tuple(files.get(skill_id, [])),
            )
            for skill_id in parsed
        ]

    def filter_available_ids(
        self,
        skill_ids: list[str],
        *,
        user_id: int,
        organization_id: uuid.UUID,
    ) -> list[str]:
        """Return the normalized *skill_ids* that are still usable, in order.

        Persisted selections outlive their skills: a skill deleted (or no
        longer released) after it was chosen drops out instead of failing
        every later run that inherits the selection.
        """
        normalized = self.normalize_ids(skill_ids)
        if not normalized:
            return []
        usable = {
            str(skill_id)
            for skill_id in self._usable_by_id(
                user_id=user_id, organization_id=organization_id
            )
        }
        result: list[str] = []
        for raw in normalized:
            try:
                key = str(uuid.UUID(raw))
            except ValueError:
                continue
            if key in usable:
                result.append(raw)
        return result

    @staticmethod
    def merge_bodies(
        explicit: Iterable[SkillDocumentLike] | None,
        plugin_bodies: Iterable[SkillDocumentLike] | None,
    ) -> list[SkillDocumentLike]:
        """Merge plugin skills before explicit selections (deduped by content)."""
        merged: list[SkillDocumentLike] = []
        seen: set[str] = set()
        for document in [*(plugin_bodies or []), *(explicit or [])]:
            if isinstance(document, SkillPackage):
                key, empty = document.digest, not document.markdown.strip()
            else:
                key, empty = str(document or ""), not str(document or "").strip()
            if empty or key in seen:
                continue
            seen.add(key)
            merged.append(document)
        return merged

    @staticmethod
    def read_blobs(hashes: Iterable[str]) -> dict[str, bytes]:
        """Return the bytes of stored skill files by content hash."""
        return SkillBlobRepository.read(hashes)
