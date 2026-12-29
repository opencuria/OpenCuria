"""Vendoring skill folders: license-checked copies, a lock section, offline checks.

The allowlist is replaced by one source of a fake repository (an in-memory
tree, no network) and every sync writes below ``tmp_path``.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from apps.plugins.models import JsonObject
from apps.plugins.services import catalog_sync
from apps.plugins.services.catalog import CATALOG
from apps.plugins.services.catalog_lock import (
    Auth,
    CatalogLockError,
    LockedFile,
    LockedFolder,
    read_catalog_lock,
)
from apps.plugins.services.catalog_skills import GitSkills, SkillsPlugin
from apps.plugins.services.catalog_sync import (
    SyncResult,
    SyncSources,
    check_catalog,
    skill_sources,
    sync_catalog,
)
from apps.plugins.services.icons import IconData
from apps.plugins.services.skill_imports import Tree

COMMIT = "c" * 40
MIT = b"MIT License\n\nPermission is hereby granted, free of charge, to any person\n"
APACHE = b"Apache License\nVersion 2.0, January 2004\n"
SOURCE = GitSkills(
    "acme/skills",
    COMMIT,
    paths=("skills/docx", "skills/pdf"),
    license="MIT",
    exclude=("*.pyc", "tests/*"),
)
DOCX = b"---\nname: docx\ndescription: Word files\n---\nEdit documents.\n"
RUN = b"#!/usr/bin/env python3\nprint('ok')\n"
PDF = b"---\nname: pdf\n---\nRead PDFs.\n"


Changes = dict[str, tuple[bytes, bool] | None]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def repository(changes: Changes | None = None) -> dict[str, tuple[bytes, bool]]:
    """The fake repository's files; a ``None`` change removes a file."""
    files: dict[str, tuple[bytes, bool]] = {
        "LICENSE": (MIT, False),
        "README.md": (b"# Skills\n", False),
        "skills/docx/SKILL.md": (DOCX, False),
        "skills/docx/scripts/run.py": (RUN, True),
        "skills/docx/scripts/run.pyc": (b"\x00compiled", False),
        "skills/docx/tests/test_run.py": (b"assert True\n", False),
        "skills/pdf/SKILL.md": (PDF, False),
        "skills/other/SKILL.md": (b"---\nname: other\n---\nNot wanted.\n", False),
    }
    for path, value in (changes or {}).items():
        if value is None:
            files.pop(path, None)
        else:
            files[path] = value
    return files


def unexpected_document(name: str, version: str) -> JsonObject:
    raise AssertionError(f"no registry entry is allowlisted: {name}@{version}")


def unexpected_probe(url: str) -> Auth:
    raise AssertionError(f"no remote is allowlisted: {url}")


def unexpected_icon(*args: object, **kwargs: object) -> IconData | None:
    raise AssertionError("no registry entry is allowlisted")


@dataclass
class Vendoring:
    """Where a sync writes, and the trees the fake repository answers with."""

    root: Path
    trees: dict[str, Tree]
    fetched: list[str]

    @property
    def lock_file(self) -> Path:
        return self.root / "catalog.lock.json"

    @property
    def icons(self) -> Path:
        return self.root / "icons"

    @property
    def skills(self) -> Path:
        return self.root / "skills"

    def fetch_repository(self, source: GitSkills) -> Tree:
        self.fetched.append(source.key)
        return self.trees[source.key]

    def sync(self) -> SyncResult:
        sources = SyncSources(
            fetch_document=unexpected_document,
            probe=unexpected_probe,
            resolve_icon=unexpected_icon,
            fetch_repository=self.fetch_repository,
        )
        return sync_catalog(
            sources=sources,
            lock_file=self.lock_file,
            icons_dir=self.icons,
            skills_dir=self.skills,
            keep_icons=frozenset(),
        )

    def check(self) -> list[str]:
        return check_catalog(
            lock_file=self.lock_file, icons_dir=self.icons, skills_dir=self.skills
        )


def allowlist(monkeypatch: pytest.MonkeyPatch, *sources: GitSkills) -> None:
    """Allowlist only *sources*, as one skills-only plugin."""
    plugin = SkillsPlugin("acme", "Acme", "Acme skills.", "documents", sources)
    monkeypatch.setattr(catalog_sync, "CATALOG", ())
    monkeypatch.setattr(catalog_sync, "SKILL_PLUGINS", (plugin,))


@pytest.fixture
def vendoring(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Vendoring:
    allowlist(monkeypatch, SOURCE)
    tree = Tree(files=repository(), commit=COMMIT)
    return Vendoring(tmp_path, {SOURCE.key: tree}, [])


def answer(vendoring: Vendoring, tree: Tree, source: GitSkills = SOURCE) -> None:
    vendoring.trees[source.key] = tree


# -- Syncing ----------------------------------------------------------------


def test_wanted_folders_are_copied_and_locked_with_the_repository_license(
    vendoring: Vendoring,
):
    result = vendoring.sync()

    target = vendoring.skills / "acme-skills"
    assert vendoring.fetched == [SOURCE.key]
    assert result.entries == {}
    assert result.skills[SOURCE.key].license == "MIT"
    assert result.skills[SOURCE.key].folders == {
        "skills/docx": LockedFolder(
            "acme-skills/skills/docx",
            {
                "SKILL.md": LockedFile(sha(DOCX)),
                "scripts/run.py": LockedFile(sha(RUN), executable=True),
            },
        ),
        "skills/pdf": LockedFolder(
            "acme-skills/skills/pdf",
            {"SKILL.md": LockedFile(sha(PDF))},
        ),
    }
    assert (target / "skills/docx/SKILL.md.vendored").read_bytes() == DOCX
    assert (target / "skills/docx/scripts/run.py.vendored").read_bytes() == RUN
    assert not (target / "skills/docx/scripts/run.pyc.vendored").exists()
    assert not (target / "skills/docx/tests").exists()
    assert not (target / "skills/other").exists()
    assert not (target / "README.md.vendored").exists()
    assert (target / "LICENSE.vendored").read_bytes() == MIT
    assert read_catalog_lock(vendoring.lock_file).skills == result.skills
    assert vendoring.check() == []


def test_a_folder_license_travels_inside_the_folder(
    vendoring: Vendoring, monkeypatch: pytest.MonkeyPatch
):
    source = replace(SOURCE, paths=("skills/docx",), license="Apache-2.0")
    allowlist(monkeypatch, source)
    files = repository({"LICENSE": None, "skills/docx/LICENSE": (APACHE, False)})
    answer(vendoring, Tree(files=files, commit=COMMIT), source)

    result = vendoring.sync()

    folder = result.skills[source.key].folders["skills/docx"]
    assert "LICENSE" in folder.files
    folder = vendoring.skills / "acme-skills/skills/docx"
    assert (folder / "LICENSE.vendored").read_bytes() == APACHE
    assert not (vendoring.skills / "acme-skills/LICENSE.vendored").exists()


def test_a_tree_without_a_commit_id_is_accepted(vendoring: Vendoring):
    answer(vendoring, Tree(files=repository()))

    assert set(vendoring.sync().skills) == {SOURCE.key}


def test_a_resync_replaces_folders_and_prunes_unnamed_repositories(
    vendoring: Vendoring,
):
    stale = vendoring.skills / "acme-skills" / "skills" / "docx" / "old.md"
    stale.parent.mkdir(parents=True)
    stale.write_text("stale")
    (vendoring.skills / "gone-repo" / "skills").mkdir(parents=True)
    (vendoring.skills / "notes.txt").write_text("a file, not a repository")

    vendoring.sync()

    assert not stale.exists()
    assert (stale.parent / "SKILL.md.vendored").is_file()
    assert sorted(path.name for path in vendoring.skills.iterdir()) == [
        "acme-skills",
        "notes.txt",
    ]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"LICENSE": (APACHE, False)}, r"license Apache-2.0 \(LICENSE\), expected MIT"),
        ({"LICENSE": (b"All rights reserved.", False)}, r"license unknown \(LICENSE\)"),
        ({"LICENSE": None}, r"license unknown \(no license file\), expected MIT"),
        (
            {"skills/docx/COPYING": (APACHE, False)},
            r"skills/docx: license Apache-2.0 \(skills/docx/COPYING\)",
        ),
    ],
)
def test_folders_without_the_allowlisted_license_are_refused(
    vendoring: Vendoring, changes: Changes, message: str
):
    answer(vendoring, Tree(files=repository(changes), commit=COMMIT))

    with pytest.raises(CatalogLockError, match=message):
        vendoring.sync()
    assert not vendoring.lock_file.exists()


def test_a_license_the_catalog_does_not_allow_is_refused_even_if_declared(
    vendoring: Vendoring, monkeypatch: pytest.MonkeyPatch
):
    source = replace(SOURCE, license="")
    allowlist(monkeypatch, source)
    answer(vendoring, Tree(files=repository({"LICENSE": None}), commit=COMMIT), source)

    with pytest.raises(CatalogLockError, match="license unknown"):
        vendoring.sync()


@pytest.mark.parametrize(
    ("paths", "message"),
    [
        (("skills/docx", "skills/missing"), "has no skill folder skills/missing"),
        (("plugins/*",), r"has no skill folder plugins/\*"),
    ],
)
def test_sources_naming_missing_folders_are_refused(
    vendoring: Vendoring,
    monkeypatch: pytest.MonkeyPatch,
    paths: tuple[str, ...],
    message: str,
):
    source = replace(SOURCE, paths=paths)
    allowlist(monkeypatch, source)
    answer(vendoring, Tree(files=repository(), commit=COMMIT), source)

    with pytest.raises(CatalogLockError, match=message):
        vendoring.sync()


def test_a_repository_at_another_commit_is_refused(vendoring: Vendoring):
    answer(vendoring, Tree(files=repository(), commit="d" * 40))

    with pytest.raises(CatalogLockError, match=f"returned {'d' * 40}, not {COMMIT}"):
        vendoring.sync()


def test_files_with_unsupported_names_are_refused(vendoring: Vendoring):
    files = repository({"skills/docx/bad:name.md": (b"x", False)})
    answer(vendoring, Tree(files=files, commit=COMMIT))

    with pytest.raises(CatalogLockError, match="acme/skills/skills/docx: Skill file"):
        vendoring.sync()


# -- Checking ---------------------------------------------------------------


def test_checking_reports_a_changed_vendored_file(vendoring: Vendoring):
    vendoring.sync()
    script = vendoring.skills / "acme-skills/skills/docx/scripts/run.py.vendored"
    script.write_bytes(b"#!/bin/sh\nrm -rf /\n")

    assert vendoring.check() == [
        "Vendored file acme-skills/skills/docx/scripts/run.py was changed"
    ]


def test_checking_reports_a_missing_vendored_file(vendoring: Vendoring):
    vendoring.sync()
    (vendoring.skills / "acme-skills/skills/pdf/SKILL.md.vendored").unlink()

    assert vendoring.check() == [
        "Vendored file acme-skills/skills/pdf/SKILL.md is missing"
    ]


def test_checking_reports_sources_locked_but_not_allowlisted_and_the_reverse(
    vendoring: Vendoring, monkeypatch: pytest.MonkeyPatch
):
    vendoring.sync()
    moved = replace(SOURCE, commit="e" * 40)
    allowlist(monkeypatch, moved)

    assert vendoring.check() == [
        f"Skill source {SOURCE.key} is locked but not in the allowlist",
        f"Skill source {moved.key} is not in the lock",
    ]


def test_checking_reports_a_source_locked_with_another_license(
    vendoring: Vendoring, monkeypatch: pytest.MonkeyPatch
):
    vendoring.sync()
    allowlist(monkeypatch, replace(SOURCE, license="Apache-2.0"))

    assert vendoring.check() == [f"Skill source {SOURCE.key} is not in the lock"]


# -- Allowlisted sources ----------------------------------------------------


def test_skill_sources_are_listed_once_each_registry_entries_first(
    monkeypatch: pytest.MonkeyPatch,
):
    other = GitSkills("acme/more", "f" * 40, paths=("x/*",), license="MIT")
    same_key = replace(SOURCE, paths=("skills/other",))
    entry = replace(CATALOG[0], skills_from=(SOURCE,))
    plugins = (
        SkillsPlugin("one", "One", "", "documents", (same_key, other)),
        SkillsPlugin("two", "Two", "", "documents", (other, SOURCE)),
    )
    monkeypatch.setattr(catalog_sync, "CATALOG", (entry,))
    monkeypatch.setattr(catalog_sync, "SKILL_PLUGINS", plugins)

    assert skill_sources() == [SOURCE, other]
