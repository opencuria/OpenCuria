"""The skills selected in OpenCuria, as folders that Codex discovers by itself."""

from __future__ import annotations

from collections.abc import Sequence
from typing import cast

from apps.harness.access.base import WorkspaceAccessor
from apps.harness.access.skill_trees import (
    BlobLoader,
    SkillFolder,
    SkillRoot,
    SkillTreeError,
    sync_skill_folders,
)
from apps.harness.tools.skill import load_skill_blobs
from apps.plugins.services.skill_documents import (
    SkillPackage,
    as_skill_package,
    parse_skill_markdown,
    render_skill_markdown,
    skill_identifier,
)

MAX_SKILLS = 128
MAX_SKILL_BYTES = 64 * 1024


def codex_skill_folders(skills: object) -> list[SkillFolder]:
    """Validate selected skills and name their folders (frontmatter names).

    Codex discovers skills by their SKILL.md; the folder name only has to be
    unique.
    """
    if not isinstance(skills, list | tuple):
        raise TypeError("Codex skills must be a list of at most 128 skills")
    items = list(cast("Sequence[object]", skills))
    if len(items) > MAX_SKILLS:
        raise ValueError("Codex skills must be a list of at most 128 skills")
    folders: list[SkillFolder] = []
    used: set[str] = set()
    for index, item in enumerate(items):
        if not isinstance(item, str | SkillPackage):
            raise TypeError("Codex skills must be SKILL.md texts or folders")
        package = as_skill_package(item)
        if len(package.markdown.encode()) > MAX_SKILL_BYTES:
            raise ValueError("Codex skill body exceeds the managed size limit")
        if not package.markdown.strip():
            continue
        document = parse_skill_markdown(package.markdown)
        name = skill_identifier(document.name or f"opencuria-skill-{index + 1:03d}")
        base, suffix = name, 2
        while name in used:
            name = f"{base[:60]}-{suffix}"
            suffix += 1
        used.add(name)
        markdown = package.markdown.strip()
        if not markdown.startswith("---\n"):
            markdown = render_skill_markdown(
                identifier=name, description="OpenCuria selected skill", body=markdown
            ).strip()
        folders.append(
            SkillFolder(name, SkillPackage(markdown=markdown, files=package.files))
        )
    return folders


async def materialize_skills(
    accessor: WorkspaceAccessor,
    home: str,
    skills: object,
    *,
    load: BlobLoader = load_skill_blobs,
) -> None:
    """Publish selected skill folders through native Codex discovery, not prompts.

    Only folders OpenCuria wrote are replaced or removed; Codex's own skills
    stay.
    """
    folders = codex_skill_folders(skills)
    try:
        await sync_skill_folders(
            accessor, SkillRoot(f"{home}/skills", prune="managed"), folders, load=load
        )
    except SkillTreeError:
        raise ValueError("Codex skill folders could not be written") from None
