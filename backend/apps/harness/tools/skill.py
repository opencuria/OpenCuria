"""Skill tool: load the instructions of a plugin skill on demand.

The system prompt lists the name and description of every skill of the
plugins enabled in the workspace; the agent loads a skill's Markdown with
this tool when a task matches (progressive disclosure). A skill with
supporting files (scripts, references, assets) is written as a folder to
``/workspace/.opencuria/skills/<name>/`` when it is loaded, and the tool
names that path so relative references and scripts work. The catalog is
shared with the plugin reloader, so skills added mid-run are loadable at
once.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from asgiref.sync import sync_to_async
from pydantic import BaseModel, Field
from typing_extensions import override

from apps.harness.access.skill_trees import (
    NATIVE_SKILLS_ROOT,
    BlobLoader,
    SkillFolder,
    SkillRoot,
    SkillTreeError,
    TreeOpener,
    sync_skill_folders,
)
from apps.plugins.services.runtime_snapshot import SkillEntry
from apps.plugins.services.skill_documents import (
    SkillDocumentLike,
    SkillPackage,
    as_skill_package,
    skill_identifier,
)
from apps.plugins.services.skills import PluginSkillService

from .base import Tool, ToolContext, ToolError, ToolResult


async def load_skill_blobs(hashes: list[str]) -> dict[str, bytes]:
    """Load stored skill file bytes by content hash (database)."""
    return await sync_to_async(PluginSkillService.read_blobs)(hashes)


async def write_native_folder(
    opener: TreeOpener,
    name: str,
    package: SkillPackage,
    *,
    load: BlobLoader = load_skill_blobs,
) -> str:
    """Write a skill folder for the native engine; return its path."""
    await sync_skill_folders(
        opener, SkillRoot(NATIVE_SKILLS_ROOT), [SkillFolder(name, package)], load=load
    )
    return f"{NATIVE_SKILLS_ROOT}/{name}"


def _file_list(package: SkillPackage) -> str:
    paths = [ref.path for ref in package.files]
    shown = ", ".join(paths[:40]) + (" …" if len(paths) > 40 else "")
    return f"Files: {shown}"


async def selected_skill_documents(
    opener: TreeOpener,
    skills: Sequence[SkillDocumentLike],
    *,
    load: BlobLoader = load_skill_blobs,
) -> list[str]:
    """Return selected skills as SKILL.md texts; write the folders of those with files.

    A skill whose folder cannot be written is still applied, without files.
    """
    documents: list[str] = []
    for item in skills:
        package = as_skill_package(item)
        text = package.markdown.strip()
        if package.files:
            name = skill_identifier(package.name or "skill")
            try:
                path = await write_native_folder(opener, name, package, load=load)
            except SkillTreeError:
                documents.append(text)
                continue
            text += (
                f"\n\nThis skill's folder is {path}; resolve its relative paths "
                f"there.\n{_file_list(package)}"
            )
        documents.append(text)
    return documents


class SkillCatalog:
    """The plugin skills an agent can load in one run (mutable)."""

    def __init__(self, entries: list[SkillEntry] | None = None) -> None:
        self._entries: dict[str, SkillEntry] = {}
        self.replace(entries or [])

    def replace(self, entries: list[SkillEntry]) -> tuple[list[str], list[str]]:
        """Swap in *entries*; return the added and removed identifiers."""
        before = set(self._entries)
        self._entries = {entry.identifier: entry for entry in entries}
        after = set(self._entries)
        return sorted(after - before), sorted(before - after)

    def get(self, identifier: str) -> SkillEntry | None:
        """Return the entry addressed by *identifier* (case-insensitive)."""
        wanted = (identifier or "").strip().lower()
        return self._entries.get(wanted) or next(
            (
                entry
                for entry in self._entries.values()
                if entry.name.strip().lower() == wanted
            ),
            None,
        )

    def entries(self) -> list[SkillEntry]:
        """All entries in catalog order."""
        return list(self._entries.values())

    def __bool__(self) -> bool:
        return bool(self._entries)


class SkillArgs(BaseModel):
    """Arguments for the skill tool."""

    name: str = Field(description="The name of a skill from the available skills list.")


class SkillTool(Tool[SkillArgs]):
    """Return the full instructions of one available plugin skill."""

    name = "skill"
    description = (
        "Load a skill: its specialized instructions for a task. Use it when the "
        "task at hand matches one of the available skills listed in the system "
        "prompt, before you start the task. The name must match an available "
        "skill."
    )
    args_schema = SkillArgs
    permission_key = "skill"

    def __init__(
        self, catalog: SkillCatalog, *, load: BlobLoader = load_skill_blobs
    ) -> None:
        self.catalog = catalog
        self.load = load

    def title(self, args: SkillArgs) -> str:
        """Return a short title for a skill invocation."""
        return f"Skill {args.name}"[:120]

    @override
    async def execute(
        self, args: BaseModel | dict[str, Any], ctx: ToolContext
    ) -> ToolResult:
        """Return the skill's Markdown wrapped in a skill block."""
        validated = self.coerce_args(args)
        entry = self.catalog.get(validated.name)
        if entry is None:
            available = ", ".join(e.identifier for e in self.catalog.entries())
            raise ToolError(
                f"Unknown skill '{validated.name}'. Available: {available or 'none'}",
                tool=self.name,
            )
        package = entry.package()
        path = ""
        if package.files:
            try:
                path = await write_native_folder(
                    ctx.accessor, entry.identifier, package, load=self.load
                )
            except SkillTreeError as exc:
                raise ToolError(
                    f"Skill '{entry.identifier}' could not be written to the "
                    f"workspace: {exc}",
                    tool=self.name,
                ) from None
        location = f' path="{path}"' if path else ""
        files = f"\n{_file_list(package)} (relative to {path})" if path else ""
        return ToolResult(
            output=(
                f'<skill name="{entry.identifier}" plugin="{entry.plugin_name}"'
                f"{location}>\n{entry.body.strip()}\n</skill>{files}"
            ),
            metadata={
                "skill": entry.identifier,
                "plugin": entry.plugin_name,
                **({"path": path} if path else {}),
            },
        )
