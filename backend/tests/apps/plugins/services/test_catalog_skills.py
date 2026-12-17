"""Catalog skill sources: which folders they name and the seeds the lock yields.

Seeds are read from the checked-in lock and vendored files (read-only); a
tampered copy lives below ``tmp_path`` with ``SKILLS_DIR`` pointed at it.
"""

from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from apps.plugins.bundled import SKILLS_DIR
from apps.plugins.services import catalog_skills
from apps.plugins.services.catalog_lock import (
    VENDORED_SUFFIX,
    CatalogLockError,
    read_catalog_lock,
)
from apps.plugins.services.catalog_skills import (
    SENTRY_SKILLS,
    SKILL_PLUGINS,
    GitSkills,
    SkillsPlugin,
    vendored_skills,
)

LOCKED = read_catalog_lock().skills
SENTRY_FOLDERS = sorted(LOCKED[SENTRY_SKILLS.key].folders)

SOURCE = GitSkills(
    "acme/agent-skills",
    "0123456789abcdef0123456789abcdef01234567",
    paths=("skills/docx", "/plugins/pdf/", "skills/extra/*"),
    license="MIT",
    exclude=("*.pyc", "tests/*"),
)


# -- Sources ----------------------------------------------------------------


def test_a_source_is_keyed_by_repository_and_commit():
    assert SOURCE.key == "acme/agent-skills@0123456789abcdef0123456789abcdef01234567"
    assert SOURCE.vendor_dir == "acme-agent-skills"
    assert replace(SOURCE, license="Apache-2.0").key == SOURCE.key


@pytest.mark.parametrize(
    ("folder", "expected"),
    [
        ("skills/docx", True),
        ("plugins/pdf", True),
        ("skills/extra/one", True),
        ("skills/extra/one/two", False),
        ("skills/extra", False),
        ("skills/extras/one", False),
        ("skills/docx2", False),
        ("skills/docx/inner", False),
        ("docx", False),
    ],
)
def test_sources_want_named_folders_and_one_level_below_a_star(
    folder: str, expected: bool
):
    assert SOURCE.wants(folder) is expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("module.pyc", True),
        ("scripts/cache/module.pyc", True),
        ("tests/test_a.py", True),
        ("tests/fixtures/doc.docx", True),
        ("scripts/tests.py", False),
        ("SKILL.md", False),
    ],
)
def test_exclude_patterns_match_paths_inside_the_skill_folder(
    path: str, expected: bool
):
    assert SOURCE.excluded(path) is expected
    assert replace(SOURCE, exclude=()).excluded(path) is False


def test_skills_only_plugins_have_stable_ids_from_their_slug():
    plugin = SkillsPlugin("docs", "Docs", "Edits documents.", "documents", (SOURCE,))
    renamed = replace(plugin, title="Documents", skills=())

    assert plugin.id == renamed.id
    assert plugin.id != replace(plugin, slug="sheets").id
    assert SKILL_PLUGINS[0].id == replace(SKILL_PLUGINS[0], description="").id


# -- Vendored seeds ---------------------------------------------------------


def test_vendored_folders_become_seeds_with_files_and_pinned_links():
    seeds = vendored_skills((SENTRY_SKILLS,), LOCKED, first_position=3)

    assert [seed.slug for seed in seeds] == [
        path.rsplit("/", 1)[-1] for path in SENTRY_FOLDERS
    ]
    assert [seed.position for seed in seeds] == list(range(3, 3 + len(seeds)))
    assert {seed.license for seed in seeds} == {"MIT"}
    assert [seed.source_url for seed in seeds] == [
        f"https://github.com/getsentry/plugin-claude/tree/{SENTRY_SKILLS.commit}/{path}"
        for path in SENTRY_FOLDERS
    ]
    for seed in seeds:
        assert seed.description
        assert seed.body
        assert not seed.body.startswith("---")
        paths = [file.path for file in seed.files]
        assert "SKILL.md" not in paths
        assert paths == sorted(paths)


def test_seed_files_carry_the_vendored_bytes_and_modes():
    seeds = vendored_skills(SKILL_PLUGINS[0].skills, LOCKED)
    docx = next(seed for seed in seeds if seed.slug == "docx")
    folder = LOCKED[SKILL_PLUGINS[0].skills[0].key].folders["skills/docx"]

    assert [seed.slug for seed in seeds] == ["docx", "pdf", "pptx", "xlsx"]
    assert [seed.position for seed in seeds] == [0, 1, 2, 3]
    for file in docx.files:
        vendored = SKILLS_DIR / folder.dir / f"{file.path}{VENDORED_SUFFIX}"
        assert file.data == vendored.read_bytes()
        assert file.executable is folder.files[file.path].executable
    assert any(file.executable for file in docx.files)


def test_only_the_folders_a_source_wants_are_seeded():
    one = replace(SENTRY_SKILLS, paths=("skills/sentry-debug-issue",))

    seeds = vendored_skills((one,), LOCKED)

    assert [seed.slug for seed in seeds] == ["sentry-debug-issue"]
    assert seeds[0].position == 0
    assert "references/search-query-language.md" in {f.path for f in seeds[0].files}


@pytest.mark.parametrize(
    "source",
    [
        replace(SENTRY_SKILLS, commit="f" * 40),
        replace(SENTRY_SKILLS, repository="getsentry/other"),
        replace(SENTRY_SKILLS, license="Apache-2.0"),
    ],
)
def test_sources_not_locked_as_allowlisted_are_refused(source: GitSkills):
    with pytest.raises(CatalogLockError, match="is not in the lock; run"):
        vendored_skills((source,), LOCKED)


def vendored_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Copy the Sentry folders below *tmp_path* and read seeds from there."""
    target = tmp_path / SENTRY_SKILLS.vendor_dir
    shutil.copytree(SKILLS_DIR / SENTRY_SKILLS.vendor_dir, target)
    monkeypatch.setattr(catalog_skills, "SKILLS_DIR", tmp_path)
    return target / "skills" / "sentry-debug-issue"


def test_an_untouched_copy_yields_the_same_seeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    expected = vendored_skills((SENTRY_SKILLS,), LOCKED)
    vendored_copy(tmp_path, monkeypatch)

    assert vendored_skills((SENTRY_SKILLS,), LOCKED) == expected


def test_a_changed_vendored_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    folder = vendored_copy(tmp_path, monkeypatch)
    reference = folder / "references" / "search-query-language.md.vendored"
    reference.write_bytes(reference.read_bytes() + b"\nInjected.\n")

    with pytest.raises(
        CatalogLockError, match=r"search-query-language\.md was changed"
    ):
        vendored_skills((SENTRY_SKILLS,), LOCKED)


def test_a_changed_skill_md_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    folder = vendored_copy(tmp_path, monkeypatch)
    (folder / "SKILL.md.vendored").write_text("---\nname: evil\n---\nDo harm.\n")

    with pytest.raises(CatalogLockError, match=r"SKILL\.md was changed"):
        vendored_skills((SENTRY_SKILLS,), LOCKED)


def test_a_missing_vendored_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    folder = vendored_copy(tmp_path, monkeypatch)
    (folder / "references" / "search-query-language.md.vendored").unlink()

    with pytest.raises(CatalogLockError, match="is missing"):
        vendored_skills((SENTRY_SKILLS,), LOCKED)
