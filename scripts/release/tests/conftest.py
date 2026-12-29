"""A repository with the real files of a release, its remote and fake services."""

import copy
import dataclasses
import json
import os
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from release import tools
from release.archive import CONTENT
from release.claim import claim
from release.git import Git
from release.github import GitHub
from release.pointers import compute, file_name
from release.project import Project
from release.publish import Build, publish
from release.registry import IMAGES, Registry
from release.signatures import create_key
from release.tests.fakes import REPOSITORY, FakeGitHub, FakeRegistry, Programs
from release.versions import CHANNELS, required
from repo_rules.repository import REPO_ROOT, run_program


@pytest.fixture(scope="session", autouse=True)
def own_repositories():
    """Keep git off the repository whose hook runs the tests (GIT_INDEX_FILE)."""
    with pytest.MonkeyPatch.context() as patch:
        for name in [name for name in os.environ if name.startswith("GIT_")]:
            patch.delenv(name)
        yield


def git(root: Path, *arguments: str) -> str:
    author = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    argv = ["git", "-C", str(root), *author, *arguments]
    result = run_program(argv)
    result.check_returncode()
    return result.stdout.decode().strip()


@pytest.fixture
def clone(tmp_path) -> Git:
    """Return a clone whose remote has one commit."""
    origin, root = tmp_path / "origin.git", tmp_path / "clone"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "init", "-q", "-b", "main", str(root))
    git(root, "commit", "-q", "--allow-empty", "-m", "First")
    git(root, "remote", "add", "origin", str(origin))
    git(root, "push", "-q", "origin", "main")
    return Git(root)


def point(clone: Git, withdrawn: Sequence[str] = ()) -> None:
    """Let the pointers follow the tags of the remote."""
    versions, left = clone.released(), [required(name) for name in withdrawn]
    texts = {
        file_name(channel): compute(channel, versions, left, lambda *_: True)
        for channel in CHANNELS
    }
    files = {name: text for name, text in texts.items() if text}
    assert clone.push_pointers(clone.pointer_head(), files, "Pointers")


def release(clone, *names, withdraw=()):
    """Release a commit of its own per version; return the commits by version."""
    commits: dict[str, str] = {}
    for name in names:
        git(clone.root, "commit", "-q", "--allow-empty", "-m", name)
        commits[name] = clone.commit("HEAD")
        clone.push_tag(required(name), commits[name])
    point(clone, withdraw)
    return commits


@pytest.fixture(scope="session")
def template(tmp_path_factory):
    """Commit the working tree's release files to a repository with a remote."""
    folder = tmp_path_factory.mktemp("template")
    root, origin, key = folder / "clone", folder / "origin.git", folder / "private.key"
    git(folder, "init", "-q", "--bare", "-b", "main", str(origin))
    git(folder, "init", "-q", "-b", "main", str(root))
    wanted = [path for path in CONTENT if path != "release-keys"]
    listing = ["ls-files", "-z", "--cached", "--others", "--exclude-standard", "--"]
    for name in git(REPO_ROOT, *listing, *wanted, "runner/tests").split("\0"):
        if (REPO_ROOT / name).is_file():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO_ROOT / name, root / name)
    (root / "release-keys").mkdir()
    create_key("active", key, root)
    create_key("reserve", folder / "reserve.key", root)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "First")
    git(root, "remote", "add", "origin", str(origin))
    git(root, "push", "-q", "origin", "main", "main:dev")
    return folder


@dataclass
class World:
    """A clone, its services and shortcuts for what CI does."""

    folder: Path
    programs: Programs
    project: Project

    @property
    def root(self) -> Path:
        return self.folder / "clone"

    @property
    def origin(self) -> Path:
        return self.folder / "origin.git"

    @property
    def key(self) -> str:
        return (self.folder / "private.key").read_text()

    @property
    def github(self) -> FakeGitHub:
        return self.programs.github

    @property
    def registry(self) -> FakeRegistry:
        return self.programs.registry

    @property
    def head(self) -> str:
        return git(self.root, "rev-parse", "HEAD")

    def commit(self, subject="Change something") -> str:
        """Add a commit and push it."""
        git(self.root, "commit", "-q", "--allow-empty", "-m", subject)
        git(self.root, "push", "-q", "--force", "origin", "HEAD:main")
        return self.head

    def build(self, channel, commit, version) -> Build:
        """Push the images the matrix jobs build."""
        label = str(version or "0.0-local")
        digests = {name: self.registry.push(name, label, commit) for name in IMAGES}
        for name, digest in digests.items():
            known = self.github.packages.get(name, {}).values()
            if digest in {package["name"] for package in known}:
                continue
            self.github.package(name, digest, [])
            for part in self.registry.images[digest]["parts"]:
                self.github.package(name, part, [])
        return Build(channel, commit, version, digests)

    def release(self, channel, commit=None, major=1, key=None):
        """Run the jobs of CI for a commit and return its version."""
        commit = commit or self.commit()
        version = claim(self.project, channel, major, commit)
        build = self.build(channel, commit, version)
        publish(self.project, build, key or self.key)
        return version

    def keys(self, **changes) -> dict[str, str]:
        """Replace public keys: ``new=True`` adds a pair, ``active=False`` removes one."""
        private = {}
        for name, wanted in changes.items():
            if wanted:
                path = self.folder / f"{name}.key"
                create_key(name, path, self.root)
                private[name] = path.read_text()
            else:
                (self.root / "release-keys" / f"{name}.pem").unlink()
        git(self.root, "add", "-A", "release-keys")
        return private

    def pointer(self, name) -> dict[str, Any]:
        """Return a pointer as an installation downloads it; empty without one."""
        try:
            return json.loads(git(self.origin, "show", f"releases:{name}.json"))
        except subprocess.CalledProcessError:
            return {}

    def visible(self) -> dict[str, dict[str, Any]]:
        """Return the releases everybody sees by their tag."""
        return {
            release["tag_name"]: release
            for release in self.github.releases.values()
            if not release["draft"]
        }

    @property
    def latest(self) -> str | None:
        """Return the tag of the release GitHub shows as the latest."""
        number = self.github.latest
        return None if number is None else self.github.releases[number]["tag_name"]

    def tagged(self, name, tag) -> str | None:
        """Return the version of the image a tag names."""
        digest = self.registry.tags.get(f"{name}:{tag}")
        if digest is None:
            return None
        labels = self.registry.images[digest]["labels"]
        return labels["org.opencontainers.image.version"]


def start(source, folder, monkeypatch, github, registry) -> World:
    """Copy the repository and its remote and replace GitHub and the registry."""
    shutil.copytree(source, folder, symlinks=True)
    origin = folder / "origin.git"
    git(folder / "clone", "remote", "set-url", "origin", str(origin))
    programs = Programs(dataclasses.replace(github, origin=origin), registry)
    monkeypatch.setattr(tools, "run_program", programs)
    monkeypatch.setattr(tools.shutil, "which", lambda name: name)
    monkeypatch.setattr(tools, "PAUSES", (0.0, 0.0))
    project = Project(Git(folder / "clone"), GitHub(REPOSITORY), Registry())
    return World(folder, programs, project)


def resume(prepared: World, folder, monkeypatch) -> World:
    """Continue a copy of a world, so expensive states are built once."""
    github, registry = copy.deepcopy((prepared.github, prepared.registry))
    return start(prepared.folder, folder, monkeypatch, github, registry)


@pytest.fixture
def world(template, tmp_path, monkeypatch) -> World:
    """Start without any release."""
    github, registry = FakeGitHub(tmp_path), FakeRegistry()
    return start(template, tmp_path / "world", monkeypatch, github, registry)


@pytest.fixture(scope="session")
def prepare(template, tmp_path_factory):
    """Build a state once: call it with a function that works on a fresh world."""

    def build(steps) -> World:
        folder = tmp_path_factory.mktemp("prepared") / "world"
        with pytest.MonkeyPatch.context() as patch:
            github, registry = FakeGitHub(folder), FakeRegistry()
            world = start(template, folder, patch, github, registry)
            steps(world)
        return world

    return build
