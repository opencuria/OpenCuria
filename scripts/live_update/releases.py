"""The releases of this test, made by the code of ``scripts/release``.

They are signed with a throwaway key; their images are in a registry and their files on
a server of this machine. The images of the checkout are built once; what a release has
of its own (its number, or something broken) is a thin layer on top. The other files
come from a commit in a scratch clone, so the archive is the one a release would have.
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from live_update.tools import ask, wait_for
from release import pointers
from release.archive import archive_name, write_archive
from release.bases import Base, last_release
from release.git import Git
from release.manifest import MANIFEST, built_images, infrastructure_images, render
from release.signatures import KEYS, create_key, sign, trusted_keys
from release.tools import run, say
from release.versions import Version
from repo_rules.compatibility import parse_register
from repo_rules.repository import REPO_ROOT
from repo_rules.word_ban import REGISTER

#: Where the images of the releases are; Docker needs no certificate on this address.
REGISTRY = "127.0.0.1:5000"
REGISTRY_CONTAINER = "live-update-registry"
#: The images of the checkout, before they get a number.
BUILT = "live-update"
#: What the images of an unreleased checkout call themselves.
_LOCAL = "0.0-local"
_PUBLISHED = "https://github.com/opencuria/OpenCuria/releases/download"
#: What git has to know here: who commits, and that the checkout may belong to whoever
#: cloned it although it runs as root.
IDENTITY = {
    "GIT_AUTHOR_NAME": "live update",
    "GIT_AUTHOR_EMAIL": "live-update@invalid",
    "GIT_COMMITTER_NAME": "live update",
    "GIT_COMMITTER_EMAIL": "live-update@invalid",
    "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "safe.directory",
    "GIT_CONFIG_VALUE_0": "*",
}


@dataclass(frozen=True)
class Change:
    """What a release has besides the checkout."""

    #: Lines of a Dockerfile on top of the backend.
    backend: str = ""
    #: Text of files of the archive, by path.
    files: Mapping[str, str] = field(default_factory=dict[str, str])
    #: The key it is signed with, and those it brings along.
    signer: str = "active"
    keys: tuple[str, ...] = ("active",)


#: A release that works.
GOOD = Change()


@dataclass(frozen=True)
class Made:
    """A release that was made."""

    signer: str
    keys: frozenset[str]


class Workshop:
    """Makes releases and says which one the installations should run."""

    def __init__(self, directory: Path, prefix: str = BUILT) -> None:
        self._prefix = prefix
        #: What the file server hands out below ``/releases/``.
        self.served = directory / "served"
        self._clone = Git(directory / "clone")
        self._secrets = directory / "private"
        self._keys = directory / "keys"
        self._build = directory / "image"
        self.made: dict[Version, Made] = {}
        for folder in (self.served / "releases", self._secrets, self._build):
            folder.mkdir(parents=True)
        (self._keys / KEYS).mkdir(parents=True)
        self._secrets.chmod(0o700)
        os.environ.update(IDENTITY)
        run(
            ["git", "clone", "--quiet", "--bare", str(REPO_ROOT), str(self._clone.root)]
        )
        for name in ("active", "reserve"):
            create_key(name, self._secrets / name, self._keys)
        start_registry()

    @property
    def first(self) -> tuple[Version, Base | None]:
        """The release to begin with: the last one of main, else this checkout."""
        base = last_release(Git(REPO_ROOT))
        if base is not None:
            return base.version, base
        register = parse_register((REPO_ROOT / REGISTER).read_text(encoding="utf-8"))
        return Version(register.major, 0), None

    def make(
        self, version: Version, change: Change = GOOD, base: Base | None = None
    ) -> None:
        """Make a release and put it on the server; nobody is told of it yet.

        With *base* it is the release that was published from there.
        """
        parent = base.commit if base else self._clone.commit("HEAD")
        if base is not None:
            run(
                ["git", "fetch", "--quiet", str(REPO_ROOT), parent],
                root=self._clone.root,
            )
        keys = {
            f"{KEYS}/{name}.pem": (self._keys / KEYS / f"{name}.pem").read_text("utf-8")
            for name in change.keys
        }
        commit = self._commit(parent, {**change.files, **keys})
        images = _published_images(version) if base else self._images(version, change)
        compose = self._clone.read(commit, "compose.yml") or ""
        folder = self.served / "releases" / "files" / version.tag
        folder.mkdir(parents=True)
        archive = write_archive(version, commit, folder, self._clone.root)
        images = {**images, **infrastructure_images(compose)}
        manifest = folder / MANIFEST
        manifest.write_text(
            render(version, commit, images, archive, datetime.now(UTC)), "utf-8"
        )
        secret = (self._secrets / change.signer).read_text("utf-8")
        sign(manifest, secret, trusted_keys(self._keys))
        self.made[version] = Made(change.signer, frozenset(change.keys))
        say(f"Made the release {version}")

    def point(self, withdrawn: Collection[Version] = ()) -> None:
        """Let main name the newest release, as a run of CI does.

        An installer without a release of its own reads the keys from the branch, too.
        """
        releases = self.served / "releases"
        folder, branches = releases / "pointers", releases / "sources"
        for directory in (folder, branches):
            directory.mkdir(exist_ok=True)
        newest = max(self.made)
        source = releases / "files" / newest.tag / archive_name(newest)
        shutil.copy(source, branches / "main.tar.gz")
        text = pointers.compute("main", self.made, withdrawn, self._accepts)
        if text is None:
            raise ValueError("There is no release to point to")
        # In one go: an installation may ask at any time.
        fresh = folder / "main.json.new"
        fresh.write_text(text, "utf-8")
        fresh.rename(folder / "main.json")

    def _accepts(self, installed: Version, offered: Version) -> bool:
        return self.made[offered].signer in self.made[installed].keys

    def _commit(self, parent: str, files: Mapping[str, str]) -> str:
        """Commit *files* on top of *parent* without a working tree."""
        root = self._clone.root
        index = {**os.environ, "GIT_INDEX_FILE": str(root / "live-update-index")}
        git = ["env", f"GIT_INDEX_FILE={index['GIT_INDEX_FILE']}", "git"]
        run([*git, "read-tree", parent], root=root)
        for path, text in files.items():
            made = run(
                ["git", "hash-object", "-w", "--stdin"], stdin=text.encode(), root=root
            )
            entry = f"100644,{made.decode().strip()},{path}"
            run([*git, "update-index", "--add", "--cacheinfo", entry], root=root)
        tree = run([*git, "write-tree"], root=root).decode().strip()
        message = ["-m", "A release of the live update test"]
        commit = run(["git", "commit-tree", tree, "-p", parent, *message], root=root)
        return commit.decode().strip()

    def read(self, path: str) -> str:
        """Return a file of the checkout's commit."""
        return self._clone.read("HEAD", path) or ""

    def names(self, folder: str) -> list[str]:
        """Return the paths of the checkout's commit below a folder."""
        return sorted(self._clone.files("HEAD", folder))

    # -- images --------------------------------------------------------------------

    def build(self) -> None:
        """Build the images of the checkout, unless they are there already."""
        for name, options in _BUILDS.items():
            tag = f"{self._prefix}/{name}:built"
            if not ask(["docker", "image", "ls", "--quiet", tag]):
                say(f"Building the {name} image")
                run(["docker", "build", "--quiet", "--tag", tag, *options])

    def _images(self, version: Version, change: Change) -> dict[str, str]:
        layers = {
            "backend": f"{change.backend}\nENV OPENCURIA_VERSION={version}\n",
            "webapp": f"RUN {_NUMBER.format(local=_LOCAL, version=version)}\n",
        }
        images = {
            name: self._layer(name, text, version) for name, text in layers.items()
        }
        # Nobody installs the push proxy here.
        return {**images, "push-proxy": images["backend"]}

    def _layer(self, name: str, text: str, version: Version) -> str:
        """Build and push an image on top of the one of the checkout."""
        tag = f"{REGISTRY}/opencuria/{name}:{version}"
        recipe = self._build / "Dockerfile"
        recipe.write_text(f"FROM {self._prefix}/{name}:built\n{text}", "utf-8")
        run(["docker", "build", "--quiet", "--tag", tag, str(self._build)])
        run(["docker", "push", "--quiet", tag], repeat=True)
        found = json.loads(run(["docker", "image", "inspect", tag]))[0]["RepoDigests"]
        run(["docker", "image", "rm", tag])
        return next(str(image) for image in found if str(image).startswith(REGISTRY))


_BUILDS = {
    "backend": ["backend"],
    "webapp": ["--file", "webapp/Dockerfile", "."],
}
#: Gives the built web app its number, in the files and their compressed twins.
_NUMBER = (
    "cd /usr/share/nginx/html/assets && grep -l '{local}' *.js | while read -r file; do "
    'sed -i "s/{local}/{version}/g" "$file" && gzip -9 -k -f "$file"; done'
)


def _published_images(version: Version) -> dict[str, str]:
    """Return the images of a release that people run."""
    address = f"{_PUBLISHED}/{version.tag}/{MANIFEST}"
    return built_images(run(["curl", "-fsSL", address], repeat=True).decode())


def start_registry() -> None:
    """Start the registry of this machine, if it does not run."""
    if ask(["docker", "ps", "--quiet", "--filter", f"name=^{REGISTRY_CONTAINER}$"]):
        return
    port = f"{REGISTRY}:5000"
    argv = [
        "docker",
        "run",
        "--detach",
        "--name",
        REGISTRY_CONTAINER,
        "--publish",
        port,
    ]
    run([*argv, "registry:2"], repeat=True)
    probe = ["curl", "-fsS", f"http://{REGISTRY}/v2/"]
    wait_for("the registry", lambda: ask(probe, fails=True), 60)
