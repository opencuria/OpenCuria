"""Tests for the releases of the test: real git, archives and signatures."""

import json
import os
import re
import shutil
import tarfile

import pytest

from live_update import releases
from live_update.releases import GOOD, REGISTRY, Change, Workshop
from release.signatures import signer, trusted_keys
from release.tests.conftest import git
from release.versions import required
from repo_rules.repository import REPO_ROOT

COPIED = ("compose.yml", "compatibility.toml", "install.sh")
MADE = {
    "installer/lib.sh": "true\n",
    "Caddyfile": "caddy\n",
    "backend/systemd/a.service": "[Unit]\n",
    "backend/apps/instance/migrations/0001_initial.py": "",
    "runner/src/application.py": "class RunnerApplication: ...\n",
    "runner/systemd/b.service": "[Unit]\n",
    "runner/requirements-build.lock": "",
    "runner/requirements.lock": "",
    "runner/.env.example": "",
    "push-proxy/compose.yml": "",
    "push-proxy/compose.colocated.yml": "",
    "push-proxy/Caddyfile": "",
    "release-keys/reserve.pem": "a real key of the project\n",
}
#: Docker with a registry that runs, and an answer to every question.
DOCKER = """\
case "$*" in
  "ps "*) echo registry ;;
  "image ls "*) if [ -e "$0.built" ]; then echo id; fi ;;
  "image inspect "*) echo '[{"RepoDigests": ["x/y@sha256:1", "127.0.0.1:5000/y@sha256:2"]}]' ;;
  "build --quiet --tag 127"*) cat "$5/Dockerfile" >>"$0.recipes" ;;
esac
"""
IS_GIT = re.compile("GIT_").match


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """Return a small checkout whose remote has no release yet."""
    root, origin = tmp_path / "checkout", tmp_path / "origin.git"
    root.mkdir()
    # The workshop sets some for its process; a hook of git may have set others.
    for name in [*releases.IDENTITY, *filter(IS_GIT, os.environ)]:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    for name in COPIED:
        shutil.copy(REPO_ROOT / name, root / name)
    for name, text in MADE.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "First")
    git(root, "remote", "add", "origin", str(origin))
    git(root, "push", "-q", "origin", "main")
    monkeypatch.setattr(releases, "REPO_ROOT", root)
    return root


@pytest.fixture
def workshop(checkout, programs, tmp_path):
    programs.add("docker", DOCKER)
    folder = tmp_path / "work"
    folder.mkdir()
    return Workshop(folder, "built")


def files(workshop, version):
    return workshop.served / "releases" / "files" / f"v{version}"


def pointer(workshop):
    path = workshop.served / "releases" / "pointers" / "main.json"
    return json.loads(path.read_text())


def test_a_release_is_signed_and_has_the_files_of_the_commit(workshop, checkout):
    version = required("1.0")
    change = Change(files={"Caddyfile": "broken\n", "installer/new.sh": "new\n"})

    workshop.make(version, change)

    folder = files(workshop, version)
    manifest = json.loads((folder / "release.json").read_text())
    assert manifest["version"] == "1.0"
    assert manifest["images"]["backend"] == f"{REGISTRY}/y@sha256:2"
    assert manifest["images"]["postgres"].startswith("docker.io/library/postgres@")
    keys = trusted_keys(workshop.served.parent / "keys")
    signed = folder / "release.json.sig"
    assert signer(folder / "release.json", signed, keys) == keys[0]
    with tarfile.open(folder / "opencuria-1.0.tar.gz") as archive:
        names = {name.removeprefix("opencuria-1.0/") for name in archive.getnames()}
        caddy = archive.extractfile("opencuria-1.0/Caddyfile")
        assert caddy
        assert caddy.read() == b"broken\n"
    assert {"installer/new.sh", "installer/lib.sh", "release-keys/active.pem"} <= names
    assert git(checkout, "status", "--porcelain") == ""


def test_the_images_of_a_release_are_layers_with_its_number(workshop, programs):
    workshop.make(required("1.3"), Change(backend="RUN false"))

    recipes = (programs.directory / "docker.recipes").read_text()
    assert "FROM built/backend:built\nRUN false\nENV OPENCURIA_VERSION=1.3\n" in recipes
    assert "s/0.0-local/1.3/g" in recipes
    pushed = [call for call in programs.calls if call.startswith("docker push")]
    assert pushed == [
        f"docker push --quiet {REGISTRY}/opencuria/{name}:1.3"
        for name in ("backend", "webapp")
    ]


def test_the_pointer_names_the_newest_release_that_works_and_the_stop(workshop):
    for name, change in (
        ("1.0", GOOD),
        ("1.1", Change(keys=("active", "reserve"))),
        ("1.2", Change(signer="reserve", keys=("reserve",))),
        ("1.3", Change(signer="reserve", keys=("reserve",))),
    ):
        workshop.make(required(name), change)

    workshop.point([required("1.3")])

    assert pointer(workshop)["version"] == "1.2"
    assert pointer(workshop)["stops"] == ["1.1"]
    branch = workshop.served / "releases" / "sources" / "main.tar.gz"
    with tarfile.open(branch) as archive:
        assert "opencuria-1.3/release-keys/reserve.pem" in archive.getnames()


def test_nothing_is_offered_before_there_is_a_release(workshop):
    with pytest.raises(ValueError, match="empty"):
        workshop.point()


def test_without_a_release_of_main_the_checkout_comes_first(workshop):
    assert workshop.first == (required("1.0"), None)


def test_a_published_release_brings_its_own_files_and_images(
    workshop, checkout, programs, monkeypatch
):
    version = required("1.4")
    commit = git(checkout, "rev-parse", "HEAD")
    git(checkout, "push", "-q", "origin", f"HEAD:refs/tags/{version.tag}")
    git(checkout, "checkout", "-q", "--orphan", "releases")
    (checkout / "main.json").write_text('{"version": "1.4", "withdrawn": []}')
    git(checkout, "add", "main.json")
    git(checkout, "commit", "-q", "-m", "Pointers")
    git(checkout, "push", "-q", "origin", "releases")
    git(checkout, "checkout", "-q", "main")
    images = dict.fromkeys(("backend", "webapp", "push-proxy"), "ghcr.io/o/x@sha256:9")
    programs.add("curl", f"echo '{json.dumps({'images': images})}'")

    first, base = workshop.first
    workshop.make(first, base=base)

    manifest = json.loads((files(workshop, first) / "release.json").read_text())
    assert (first, base.commit) == (version, commit)
    assert manifest["images"]["webapp"] == "ghcr.io/o/x@sha256:9"
    assert programs.calls[-1].startswith("curl -fsSL https://github.com/")


def test_images_are_built_only_when_they_are_missing(workshop, programs):
    workshop.build()
    built = [call for call in programs.calls if call.startswith("docker build")]
    (programs.directory / "docker.built").touch()
    workshop.build()

    assert [call.split()[4] for call in built] == [
        "built/backend:built",
        "built/webapp:built",
    ]
    assert [c for c in programs.calls if c.startswith("docker build")] == built


def test_the_files_of_the_checkout_can_be_read(workshop):
    folder = "backend/apps/instance/migrations"

    assert workshop.names(folder) == [f"{folder}/0001_initial.py"]
    assert workshop.read("installer/lib.sh") == "true"


def test_the_registry_is_started_when_it_is_missing(programs):
    programs.add("docker")
    programs.add("curl", "echo '{}'")

    releases.start_registry()

    started = programs.calls[1]
    assert started.startswith("docker run --detach --name live-update-registry")
    assert f"--publish {REGISTRY}:5000" in started
