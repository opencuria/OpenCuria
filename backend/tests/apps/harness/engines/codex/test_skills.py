"""The skill folders in the home of a thread."""

from __future__ import annotations

from pathlib import Path

import pytest

from apps.harness.engines.codex.skills import codex_skill_folders, materialize_skills
from tests.apps.harness.engines.codex.codex_fixtures import LocalAccessor

HOME = "/workspace/.opencuria/harness/codex/chat/config"


async def test_a_home_has_the_skills_of_its_turn_and_those_of_codex(tmp_path: Path):
    accessor = LocalAccessor(tmp_path / "workspace")
    skills = accessor.path(f"{HOME}/skills")
    own = skills / ".system/imagegen/SKILL.md"
    own.parent.mkdir(parents=True)
    own.write_text("Codex brought it.")
    await materialize_skills(accessor, HOME, ["A selected skill", "Another one"])
    selected = skills / "opencuria-skill-001/SKILL.md"
    assert "A selected skill" in selected.read_text()
    await materialize_skills(accessor, HOME, [])
    assert not selected.parent.exists()
    assert own.exists()


def test_every_skill_gets_a_folder_of_its_own():
    skill = "---\nname: Release notes\ndescription: Writes them\n---\nDo it."
    folders = codex_skill_folders([skill, "  ", skill, "No name."])
    names = ["release-notes", "release-notes-2", "opencuria-skill-004"]
    assert [folder.name for folder in folders] == names
    assert folders[0].package.markdown == skill


@pytest.mark.parametrize(
    ("skills", "error", "says"),
    [
        ("not a list", TypeError, "at most 128"),
        (["x"] * 129, ValueError, "at most 128"),
        ([b"bytes"], TypeError, "SKILL.md texts or folders"),
        (["x" * 65537], ValueError, "size limit"),
    ],
)
def test_what_is_no_selection_of_skills_is_refused(skills, error, says):
    with pytest.raises(error, match=says):
        codex_skill_folders(skills)


async def test_folders_that_cannot_be_written_end_the_start(tmp_path: Path):
    accessor = LocalAccessor(tmp_path / "workspace")
    skills = accessor.path(f"{HOME}/skills")
    skills.parent.mkdir(parents=True)
    skills.symlink_to(tmp_path)
    with pytest.raises(ValueError, match="could not be written"):
        await materialize_skills(accessor, HOME, ["A selected skill"])
