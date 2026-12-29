"""Skill folder rules: canonical relative paths, unique files and bounded sizes."""

from __future__ import annotations

import hashlib

import pytest

from apps.plugins.services import skill_folders
from apps.plugins.services.skill_folders import (
    MAX_PATH_DEPTH,
    MAX_PATH_LENGTH,
    FolderFile,
    SkillFolderError,
    check_folder,
    is_skill_file,
    looks_executable,
    normalize_path,
)

# -- Paths ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("scripts/run.sh", "scripts/run.sh"),
        ("./scripts/run.sh", "scripts/run.sh"),
        ("scripts//nested///run.sh", "scripts/nested/run.sh"),
        ("a/./b/", "a/b"),
        ("  references/api.md  ", "references/api.md"),
        ("v1.2 (copy)/a+b@c=d,e[f]~g-h_i.txt", "v1.2 (copy)/a+b@c=d,e[f]~g-h_i.txt"),
        (".hidden/.env", ".hidden/.env"),
    ],
)
def test_paths_are_normalized_to_canonical_relative_form(raw: str, expected: str):
    assert normalize_path(raw) == expected


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("", "not a relative path"),
        ("   ", "not a relative path"),
        ("/etc/passwd", "not a relative path"),
        ("scripts\\run.bat", "not a relative path"),
        ("./", "is empty"),
        ("././/", "is empty"),
        ("a/../b", "not allowed"),
        ("..", "not allowed"),
        ("a/b:c", "not allowed"),
        ("a/b\x00", "not allowed"),
        ("a/line\nbreak", "not allowed"),
        ("résumé.md", "not allowed"),
        ("a/name.", "not allowed"),
        ("a/name /b", "not allowed"),
        ("a/ name", "not allowed"),
    ],
)
def test_unsafe_or_unportable_paths_are_refused(raw: str, message: str):
    with pytest.raises(SkillFolderError, match=message):
        normalize_path(raw)


def test_paths_are_bounded_in_length_and_depth():
    longest = "a" * MAX_PATH_LENGTH
    deepest = "/".join(["d"] * MAX_PATH_DEPTH)

    assert normalize_path(longest) == longest
    assert normalize_path(deepest) == deepest
    with pytest.raises(SkillFolderError, match="too long"):
        normalize_path(longest + "a")
    with pytest.raises(SkillFolderError, match="too long"):
        normalize_path(deepest + "/d")


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("SKILL.md", True),
        ("skill.md", True),
        ("Skill.MD", True),
        ("docs/SKILL.md", False),
        ("SKILL.md.bak", False),
        ("README.md", False),
    ],
)
def test_only_the_top_level_skill_md_is_the_skill_file(path: str, expected: bool):
    assert is_skill_file(path) is expected


# -- Folders ----------------------------------------------------------------


def test_a_folder_within_the_limits_passes():
    check_folder([("README.md", 10), ("scripts/run.sh", 20), ("assets/logo.png", 0)])
    check_folder([])
    check_folder(iter([("docs/a.md", 1)]))


@pytest.mark.parametrize(
    ("entries", "message"),
    [
        ([("SKILL.md", 1)], "skill's instructions"),
        ([("a.md", 1), ("skill.md", 1)], "skill's instructions"),
        ([("Readme.md", 1), ("README.md", 1)], "'README.md' appears twice"),
        ([("docs", 1), ("docs/a.md", 1)], "'docs/a.md' lies inside the file 'docs'"),
        ([("a/b/c.md", 1), ("A/B", 1)], "'a/b/c.md' lies inside the file 'A/B'"),
    ],
)
def test_folders_breaking_a_rule_are_refused(
    entries: list[tuple[str, int]], message: str
):
    with pytest.raises(SkillFolderError, match=message):
        check_folder(entries)


def test_one_file_is_bounded_in_size(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(skill_folders, "MAX_SKILL_FILE_BYTES", 10)

    check_folder([("fits.bin", 10)])
    with pytest.raises(SkillFolderError, match=r"'big\.bin' is larger than"):
        check_folder([("big.bin", 11)])


def test_a_folder_is_bounded_in_file_count(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(skill_folders, "MAX_SKILL_FILES", 2)

    check_folder([("a", 1), ("b", 1)])
    with pytest.raises(SkillFolderError, match="at most 2 files"):
        check_folder([("a", 1), ("b", 1), ("c", 1)])


def test_a_folder_is_bounded_in_total_size(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(skill_folders, "MAX_SKILL_FOLDER_BYTES", 10)

    check_folder([("a", 5), ("b", 5)])
    with pytest.raises(SkillFolderError, match="files hold at most"):
        check_folder([("a", 5), ("b", 6)])


# -- Files ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"#!/usr/bin/env python3\nprint()\n", True),
        (b"#!", True),
        (b"", False),
        (b" #!/bin/sh", False),
        (b"\x7fELF\x02", False),
        (b"echo hi\n", False),
    ],
)
def test_a_shebang_marks_a_file_of_unknown_mode_executable(data: bytes, expected: bool):
    assert looks_executable(data) is expected


def test_folder_files_are_hashed_by_content():
    file = FolderFile("scripts/run.sh", b"echo hi\n")

    assert file.sha256 == hashlib.sha256(b"echo hi\n").hexdigest()
    assert file.executable is False
    assert FolderFile("other.sh", b"echo hi\n", True).sha256 == file.sha256
