"""Tests for the releases a change is compared with, against a real remote."""

from release.bases import Base, last_release, migrations, partners, released_versions
from release.git import Git
from release.tests.conftest import git, release
from release.versions import required


def test_without_a_release_there_is_no_base(clone):
    assert last_release(clone) is None
    assert partners(clone, 1) == []


def test_a_release_of_dev_is_no_base(clone):
    release(clone, "1.0-dev.1", "1.0-dev.2")

    assert last_release(clone) is None


def test_the_base_is_the_last_release_of_main(clone):
    commits = release(clone, "1.0", "1.1-dev.1", "1.1", "1.2-dev.1")

    assert last_release(clone) == Base(required("1.1"), commits["1.1"])


def test_a_withdrawn_release_still_counts(clone):
    """Installations run it, and its database is what the next one finds."""
    commits = release(clone, "1.0", "1.1", withdraw=["1.1"])

    assert last_release(clone) == Base(required("1.1"), commits["1.1"])


def test_a_tag_without_its_release_does_not_count(clone):
    commits = release(clone, "1.0")
    clone.push_tag(required("1.1"), clone.commit("HEAD"))

    assert released_versions(clone) == [required("1.0")]
    assert last_release(clone) == Base(required("1.0"), commits["1.0"])


def test_the_base_is_fetched_into_a_clone_that_lacks_it(clone, tmp_path):
    commits = release(clone, "1.0")
    git(clone.root, "reset", "-q", "--hard", "HEAD~1")
    git(clone.root, "push", "-q", "--force", "origin", "HEAD:main")
    fresh = tmp_path / "fresh"
    argv = ["clone", "-q", "--depth", "1", "--no-tags", "--single-branch"]
    git(tmp_path, *argv, f"file://{tmp_path / 'origin.git'}", str(fresh))

    base = last_release(Git(fresh))

    assert base is not None
    assert base == Base(required("1.0"), commits["1.0"])
    assert git(fresh, "log", "-1", "--format=%s", base.commit) == "1.0"


def test_the_first_and_the_last_release_have_to_work_with_the_code(clone):
    commits = release(clone, "1.0", "1.1", "1.2")

    assert partners(clone, 1) == [
        Base(required("1.0"), commits["1.0"]),
        Base(required("1.2"), commits["1.2"]),
    ]


def test_a_new_major_version_works_with_the_last_one_before_it(clone):
    commits = release(clone, "1.0", "1.1")
    last = Base(required("1.1"), commits["1.1"])

    assert partners(clone, 2) == [last]


def test_the_first_release_is_not_listed_twice(clone):
    release(clone, "1.0", "2.1")

    assert [str(base.version) for base in partners(clone, 2)] == ["2.1"]


def test_numbers_that_were_never_released_leave_a_gap(clone):
    release(clone, "1.3", "1.5")

    assert [str(base.version) for base in partners(clone, 1)] == ["1.3", "1.5"]


def test_the_migrations_of_a_release_are_named_by_app(clone):
    folder = clone.root / "backend" / "apps" / "harness" / "migrations"
    folder.mkdir(parents=True)
    for name in ("__init__.py", "0001_initial.py", "0002_more.py"):
        (folder / name).touch()
    (folder.parent / "0001_models.py").touch()
    git(clone.root, "add", "-A")
    release(clone, "1.0")
    base = last_release(clone)
    assert base is not None
    (folder / "0003_new.py").touch()

    assert migrations(clone, base) == ["harness.0001_initial", "harness.0002_more"]
