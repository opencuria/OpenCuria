"""Tests for the text and folders of the skills selected for one message."""

from __future__ import annotations

from apps.harness.contracts.message_skills import NO_MESSAGE_SKILLS, MessageSkills
from apps.plugins.services.skill_documents import SkillFileRef, SkillPackage


def _package(name: str, body: str, *paths: str) -> SkillPackage:
    return SkillPackage(
        markdown=f"---\nname: {name}\ndescription: d\n---\n\n{body}\n",
        files=tuple(SkillFileRef(path=p, sha256="a" * 64, size=1) for p in paths),
    )


def test_a_message_without_skills_gets_no_text() -> None:
    assert NO_MESSAGE_SKILLS.context == ""
    assert NO_MESSAGE_SKILLS.folders == ()


def test_the_instructions_name_every_skill_and_where_its_files_are() -> None:
    skills = MessageSkills(
        ("s1", "s2"),
        (
            _package("Code review", "Read the diff."),
            _package("Release", "Run scripts/tag.sh.", "scripts/tag.sh", "notes.md"),
        ),
    )

    assert skills.context == (
        "The user selected these skills for this message. "
        "Follow their instructions.\n\n"
        '<skill name="code-review">\nRead the diff.\n</skill>\n\n'
        '<skill name="release" path="/workspace/.opencuria/skills/release">\n'
        "Run scripts/tag.sh.\n</skill>\n"
        "Files: scripts/tag.sh, notes.md "
        "(relative to /workspace/.opencuria/skills/release)\n\n"
    )


def test_skills_of_the_same_name_get_their_own_folders() -> None:
    long = "x" * 80
    skills = MessageSkills(
        ("s1", "s2", "s3", "s4", "s5"),
        (
            _package("Review", "A"),
            _package("review", "B"),
            _package("REVIEW", "C"),
            _package(long, "D"),
            _package(long, "E"),
        ),
    )

    names = [folder.name for folder in skills.folders]

    assert names[:3] == ["review", "review-2", "review-3"]
    assert len(set(names)) == 5
    assert max(map(len, names)) <= 64
