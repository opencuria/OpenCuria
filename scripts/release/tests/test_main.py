"""Tests for the commands CI runs."""

import pytest

from release import __main__ as commands
from release.registry import IMAGES
from release.signatures import KEY_VARIABLE
from release.tests.conftest import git
from release.versions import required


@pytest.fixture
def ci(world, monkeypatch):
    """Prepare the environment of a CI job for a push to dev."""
    monkeypatch.setattr(commands, "_project", lambda: world.project)
    monkeypatch.setattr(commands, "REPO_ROOT", world.root)
    monkeypatch.setattr(commands, "trusted_keys", lambda: [world.root])
    monkeypatch.setenv("GITHUB_REF_NAME", "dev")
    monkeypatch.setenv("GITHUB_SHA", world.commit())
    monkeypatch.setenv("GITHUB_OUTPUT", str(world.folder / "output"))
    monkeypatch.setenv("HAS_SIGNING_KEY", "true")
    monkeypatch.setenv(KEY_VARIABLE, world.key)
    return world


def outputs(world):
    lines = (world.folder / "output").read_text().splitlines()
    return dict(line.split("=", 1) for line in lines)


def digests(world, version):
    folder = world.folder / "digests"
    folder.mkdir()
    build = world.build("dev", world.head, version)
    for name, digest in build.digests.items():
        (folder / name).write_text(digest)
    return str(folder)


def test_a_push_is_claimed_built_and_published(ci):
    assert commands.main(["claim"]) == 0
    assert outputs(ci) == {"version": "1.0-dev.1", "build": "1.0-dev.1"}

    folder = digests(ci, required("1.0-dev.1"))
    argv = ["publish", "--version", "1.0-dev.1", "--digests", folder]
    assert commands.main(argv) == 0

    assert list(ci.visible()) == ["v1.0-dev.1"]
    assert ci.tagged("backend", "dev") == "1.0-dev.1"


@pytest.mark.parametrize("secret", ["true", "false"])
def test_without_a_public_key_there_is_no_release_but_the_images_are_tagged(
    ci, monkeypatch, capsys, secret
):
    monkeypatch.setenv("HAS_SIGNING_KEY", secret)
    monkeypatch.setattr(commands, "trusted_keys", list)

    assert commands.main(["claim"]) == 0
    assert outputs(ci) == {"version": "", "build": "0.0-local"}
    text = capsys.readouterr().out
    assert text.startswith("::notice::No release: there is no public key in")

    folder = digests(ci, None)
    assert commands.main(["publish", "--version", "", "--digests", folder]) == 0
    assert ci.github.releases == {}
    assert {f"{name}:dev" for name in IMAGES} <= set(ci.registry.tags)


def test_a_public_key_without_the_secret_fails_the_run(ci, monkeypatch, capsys):
    """New installations wait for a release since the key exists: that is no success."""
    monkeypatch.setenv("HAS_SIGNING_KEY", "false")

    assert commands.main(["claim"]) == 1

    text = capsys.readouterr().out
    assert text.startswith("::error::release-keys/ holds public keys")
    assert KEY_VARIABLE in text
    assert not (ci.folder / "output").exists()
    assert ci.github.releases == {}


def test_a_release_that_was_overtaken_builds_images_without_a_number(ci, monkeypatch):
    ci.release("dev")

    assert commands.main(["claim"]) == 0

    assert outputs(ci) == {"version": "", "build": "0.0-local"}


def test_other_branches_publish_nothing(ci, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_REF_NAME", "feature")

    assert commands.main(["claim"]) == 1
    assert (
        "::error::The branch feature publishes no releases" in capsys.readouterr().out
    )


def test_withdraw_and_prune_are_commands_too(ci, capsys):
    ci.release("dev")
    ci.release("dev")

    argv = ["withdraw", "--version", "1.0-dev.2", "--reason", "Broken"]
    assert commands.main(argv) == 0
    assert commands.main(["prune"]) == 0
    assert ci.pointer("dev")["version"] == "1.0-dev.1"

    argv = ["withdraw", "--version", "latest", "--reason", "Broken"]
    assert commands.main(argv) == 1
    assert "'latest' is not a version" in capsys.readouterr().out


@pytest.fixture
def backend_job(ci, monkeypatch):
    """Prepare the environment of the job that tests the backend."""
    monkeypatch.setattr(commands, "Git", lambda: ci.project.git)
    monkeypatch.setenv("GITHUB_ENV", str(ci.folder / "env"))
    folder = ci.root / "backend" / "apps" / "harness" / "migrations"
    folder.mkdir(parents=True)
    for name in ("0001_initial.py", "0002_more.py"):
        (folder / name).touch()
    return ci


def environment(world):
    lines = (world.folder / "env").read_text().splitlines()
    return dict(line.split("=", 1) for line in lines)


@pytest.mark.parametrize("major", [1, 2])
def test_the_backends_tests_learn_the_migrations_of_the_last_release(
    backend_job, monkeypatch, major
):
    git(backend_job.root, "add", "backend/apps/harness/migrations/0001_initial.py")
    backend_job.release("main")
    monkeypatch.setattr(commands, "_major", lambda: major)

    assert commands.main(["migrations"]) == 0

    assert environment(backend_job) == {
        "RELEASED_MIGRATIONS": "harness.0001_initial",
        "MAJOR_CHANGED": "true" if major == 2 else "false",
    }


def test_without_a_release_every_new_migration_is_judged(backend_job, capsys):
    assert commands.main(["migrations"]) == 0

    assert not (backend_job.folder / "env").exists()
    assert "::notice::There is no release of main yet" in capsys.readouterr().out


def test_creating_a_key_tells_what_belongs_where(monkeypatch, tmp_path, capsys):
    made = []
    monkeypatch.setattr(
        commands,
        "create_key",
        lambda name, path: made.append((name, path)) or tmp_path / f"{name}.pem",
    )

    argv = ["create-key", "--name", "active", "--private-key", str(tmp_path / "x")]
    assert commands.main(argv) == 0

    assert made == [("active", tmp_path / "x")]
    assert "(commit it)" in capsys.readouterr().out


def test_the_project_is_the_repository_ci_runs_in(monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "opencuria/OpenCuria")

    assert commands._project().github.repository == "opencuria/OpenCuria"
