"""The skills section of the catalog lock: canonical, validated, tamper-evident.

Every vendored file is read below a ``tmp_path`` skills folder, never the
checked-in ``bundled/skills``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from apps.plugins.services.catalog_lock import (
    CatalogLockError,
    LockedFile,
    LockedFolder,
    LockedServer,
    LockedSkillSource,
    read_catalog_lock,
    render_lock,
    source_key,
)

COMMIT = "c" * 40
KEY = source_key("acme/skills", COMMIT)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def source() -> LockedSkillSource:
    return LockedSkillSource(
        repository="acme/skills",
        commit=COMMIT,
        license="MIT",
        folders={
            "skills/b": LockedFolder(
                "acme-skills/skills/b",
                {
                    "scripts/run.sh": LockedFile("2" * 64, executable=True),
                    "SKILL.md": LockedFile("1" * 64),
                },
            ),
            "skills/a": LockedFolder(
                "acme-skills/skills/a", {"SKILL.md": LockedFile("3" * 64)}
            ),
        },
    )


def test_source_keys_join_repository_and_commit():
    assert source_key("acme/skills", COMMIT) == f"acme/skills@{COMMIT}"


def test_skill_sources_round_trip_sorted_and_canonical(tmp_path: Path):
    servers = {"app.acme/acme": LockedServer("app.acme/acme", "1", {"name": "x"})}
    text = render_lock(servers, {KEY: source()})
    path = tmp_path / "lock.json"
    path.write_text(text)

    lock = read_catalog_lock(path)
    document = json.loads(text)
    folders = document["skills"][KEY]["folders"]

    assert lock.servers == servers
    assert lock.skills == {KEY: source()}
    assert render_lock(lock.servers, lock.skills) == text
    assert list(folders) == ["skills/a", "skills/b"]
    assert list(folders["skills/b"]["files"]) == ["SKILL.md", "scripts/run.sh"]
    assert folders["skills/b"]["files"] == {
        "SKILL.md": {"sha256": "1" * 64},
        "scripts/run.sh": {"executable": True, "sha256": "2" * 64},
    }
    assert document["skills"][KEY]["license"] == "MIT"


@pytest.mark.parametrize("skills", [None, {}])
def test_a_lock_without_skills_writes_no_skills_section(
    tmp_path: Path, skills: dict[str, LockedSkillSource] | None
):
    text = render_lock({}, skills)
    path = tmp_path / "lock.json"
    path.write_text(text)

    assert "skills" not in json.loads(text)
    assert read_catalog_lock(path).skills == {}


def test_only_a_true_executable_flag_marks_a_file(tmp_path: Path):
    raw = json.loads(render_lock({}, {KEY: source()}))
    files = raw["skills"][KEY]["folders"]["skills/a"]["files"]
    files["SKILL.md"]["executable"] = "yes"
    path = tmp_path / "lock.json"
    path.write_text(json.dumps(raw))

    folder = read_catalog_lock(path).skills[KEY].folders["skills/a"]

    assert folder.files["SKILL.md"] == LockedFile("3" * 64, executable=False)


def valid_source() -> dict[str, object]:
    return {
        "repository": "acme/skills",
        "commit": COMMIT,
        "license": "MIT",
        "folders": {"skills/a": {"dir": "d", "files": {"SKILL.md": {"sha256": "1"}}}},
    }


@pytest.mark.parametrize(
    ("skills", "message"),
    [
        (["x"], "malformed skills"),
        ("skills", "malformed skills"),
        ({KEY: "x"}, "Skill source .* is malformed"),
        ({KEY: {**valid_source(), "repository": ""}}, "Skill source .* is malformed"),
        ({KEY: {**valid_source(), "commit": 1}}, "Skill source .* is malformed"),
        ({KEY: {**valid_source(), "license": None}}, "Skill source .* is malformed"),
        ({KEY: {**valid_source(), "folders": []}}, "Skill source .* is malformed"),
        (
            {KEY: {**valid_source(), "folders": {"skills/a": "d"}}},
            "Skill folder 'skills/a' is malformed",
        ),
        (
            {KEY: {**valid_source(), "folders": {"skills/a": {"files": {}}}}},
            "Skill folder 'skills/a' is malformed",
        ),
        (
            {KEY: {**valid_source(), "folders": {"skills/a": {"dir": "d"}}}},
            "Skill folder 'skills/a' has no files",
        ),
        (
            {
                KEY: {
                    **valid_source(),
                    "folders": {"skills/a": {"dir": "d", "files": {"x.md": "1"}}},
                }
            },
            "Skill file skills/a/x.md is malformed",
        ),
        (
            {
                KEY: {
                    **valid_source(),
                    "folders": {
                        "skills/a": {"dir": "d", "files": {"x.md": {"sha256": 1}}}
                    },
                }
            },
            "Skill file skills/a/x.md is malformed",
        ),
    ],
)
def test_malformed_skills_sections_are_refused(
    tmp_path: Path, skills: object, message: str
):
    path = tmp_path / "lock.json"
    path.write_text(json.dumps({"servers": {}, "skills": skills}))

    with pytest.raises(CatalogLockError, match=message):
        read_catalog_lock(path)


def test_a_valid_hand_written_skills_section_is_read(tmp_path: Path):
    path = tmp_path / "lock.json"
    path.write_text(json.dumps({"servers": {}, "skills": {KEY: valid_source()}}))

    locked = read_catalog_lock(path).skills[KEY]

    assert (locked.repository, locked.commit, locked.license) == (
        "acme/skills",
        COMMIT,
        "MIT",
    )
    assert locked.folders == {
        "skills/a": LockedFolder("d", {"SKILL.md": LockedFile("1")})
    }


# -- Reading vendored files -------------------------------------------------

DATA = b"#!/bin/sh\necho hi\n"


@pytest.fixture
def skills_dir(tmp_path: Path) -> Path:
    """A skills folder holding ``acme-skills/skills/a/run.sh`` (vendored)."""
    root = tmp_path / "skills"
    folder = root / "acme-skills" / "skills" / "a"
    folder.mkdir(parents=True)
    (folder / "run.sh.vendored").write_bytes(DATA)
    (tmp_path / "escape.txt.vendored").write_bytes(DATA)
    return root


def folder_with(
    files: dict[str, bytes], directory: str = "acme-skills/skills/a"
) -> LockedFolder:
    return LockedFolder(
        directory, {path: LockedFile(sha(data)) for path, data in files.items()}
    )


def test_vendored_files_are_read_with_their_hash(skills_dir: Path):
    assert folder_with({"run.sh": DATA}).read("run.sh", skills_dir) == DATA


def test_files_the_lock_does_not_name_are_refused(skills_dir: Path):
    with pytest.raises(
        CatalogLockError, match=r"acme-skills/skills/a/other\.sh is not"
    ):
        folder_with({"run.sh": DATA}).read("other.sh", skills_dir)


@pytest.mark.parametrize(
    ("directory", "path"),
    [
        ("acme-skills/skills/a", "../../../../escape.txt"),
        ("../", "escape.txt"),
    ],
)
def test_paths_outside_the_skills_folder_are_refused(
    skills_dir: Path, directory: str, path: str
):
    folder = folder_with({path: DATA}, directory)

    with pytest.raises(CatalogLockError, match="is not a vendored file"):
        folder.read(path, skills_dir)


def test_links_pointing_outside_the_skills_folder_are_refused(skills_dir: Path):
    link = skills_dir / "acme-skills" / "skills" / "a" / "link.txt.vendored"
    link.symlink_to(skills_dir.parent / "escape.txt.vendored")

    with pytest.raises(CatalogLockError, match="is not a vendored file"):
        folder_with({"link.txt": DATA}).read("link.txt", skills_dir)


def test_missing_vendored_files_are_refused(skills_dir: Path):
    with pytest.raises(CatalogLockError, match=r"gone\.sh is missing"):
        folder_with({"gone.sh": DATA}).read("gone.sh", skills_dir)


def test_changed_vendored_files_are_refused(skills_dir: Path):
    folder = LockedFolder("acme-skills/skills/a", {"run.sh": LockedFile(sha(b"old"))})

    with pytest.raises(CatalogLockError, match=r"run\.sh was changed"):
        folder.read("run.sh", skills_dir)
