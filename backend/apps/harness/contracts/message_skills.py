"""The skills a user selected for one message.

A selection belongs to its message only. Every engine puts the skills'
instructions (:attr:`MessageSkills.context`) in front of that message's text,
and the saved history keeps them there, so later turns still show what the
message meant without applying the skills again.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property

from apps.harness.access.skill_trees import NATIVE_SKILLS_ROOT, SkillFolder
from apps.plugins.services.skill_documents import (
    SkillPackage,
    parse_skill_markdown,
    skill_identifier,
)

_INTRODUCTION = (
    "The user selected these skills for this message. Follow their instructions."
)


def skill_block(name: str, body: str, *, attributes: str = "") -> str:
    """Wrap a skill's instructions as every engine shows them to the model."""
    return f'<skill name="{name}"{attributes}>\n{body.strip()}\n</skill>'


def skill_files_note(package: SkillPackage, path: str) -> str:
    """Name a skill folder's files and what their paths are relative to."""
    paths = [ref.path for ref in package.files]
    shown = ", ".join(paths[:40]) + (" …" if len(paths) > 40 else "")
    return f"Files: {shown} (relative to {path})"


def _unique_folders(packages: tuple[SkillPackage, ...]) -> tuple[SkillFolder, ...]:
    """Name each skill's folder; skills of the same name get a number."""
    folders: list[SkillFolder] = []
    taken: set[str] = set()
    for package in packages:
        base = name = skill_identifier(package.name or "skill")
        number = 2
        while name in taken:
            suffix = f"-{number}"
            name = base[: 64 - len(suffix)] + suffix
            number += 1
        taken.add(name)
        folders.append(SkillFolder(name, package))
    return tuple(folders)


@dataclass(frozen=True)
class MessageSkills:
    """The resolved skills of one user message (none by default)."""

    ids: tuple[str, ...] = ()
    packages: tuple[SkillPackage, ...] = ()

    @cached_property
    def folders(self) -> tuple[SkillFolder, ...]:
        """The skills under the names the model sees."""
        return _unique_folders(self.packages)

    @cached_property
    def context(self) -> str:
        """The text sent ahead of the message ("" without skills)."""
        if not self.packages:
            return ""
        blocks = [_INTRODUCTION]
        for folder in self.folders:
            package = folder.package
            body = parse_skill_markdown(package.markdown).body
            if not package.files:
                blocks.append(skill_block(folder.name, body))
                continue
            path = f"{NATIVE_SKILLS_ROOT}/{folder.name}"
            block = skill_block(folder.name, body, attributes=f' path="{path}"')
            blocks.append(f"{block}\n{skill_files_note(package, path)}")
        return "\n\n".join(blocks) + "\n\n"


#: The selection of a message without skills (frozen, shared).
NO_MESSAGE_SKILLS = MessageSkills()
