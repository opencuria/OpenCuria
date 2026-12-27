"""The git repository of the releases: commits, tags and the branch of pointers."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from release.tools import ReleaseError, run
from release.versions import Version
from repo_rules.repository import REPO_ROOT, run_program

#: The branch that holds one pointer file per channel.
POINTER_BRANCH = "releases"
_AUTHOR = (
    "-c",
    "user.name=github-actions[bot]",
    "-c",
    "user.email=41898282+github-actions[bot]@users.noreply.github.com",
)


@dataclass(frozen=True)
class Git:
    """A clone with the full history, and its remote ``origin``."""

    root: Path = REPO_ROOT

    def _run(
        self, *arguments: str, stdin: bytes | None = None, repeat: bool = False
    ) -> str:
        argv = ["git", *arguments]
        output = run(argv, stdin=stdin, root=self.root, repeat=repeat)
        return output.decode("utf-8").strip()

    def _succeeds(self, *arguments: str) -> bool:
        return run_program(["git", *arguments], self.root).returncode == 0

    def commit(self, revision: str) -> str:
        """Return the full id of a commit."""
        return self._run("rev-parse", "--verify", f"{revision}^{{commit}}")

    def released(self) -> dict[Version, str]:
        """Return the commit of every version tag of the remote."""
        found: dict[Version, str] = {}
        for line in self._run(
            "ls-remote", "origin", "refs/tags/v*", repeat=True
        ).splitlines():
            commit, _, name = line.partition("\t")
            # An annotated tag is listed a second time with its commit.
            version = Version.of_tag(
                name.removeprefix("refs/tags/").removesuffix("^{}")
            )
            if version is not None:
                found[version] = commit
        return found

    def is_ancestor(self, older: str, newer: str) -> bool:
        """Whether *newer* contains *older*; not for commits the clone lacks."""
        return self._succeeds("merge-base", "--is-ancestor", older, newer)

    def subjects(self, since: str | None, until: str) -> list[str]:
        """Return the first lines of the commits after *since*, the newest first."""
        known = since is not None and self._succeeds("cat-file", "-e", since)
        span = f"{since}..{until}" if known else until
        limit = "--max-count=200"
        return self._run("log", limit, "--no-merges", "--format=%s", span).splitlines()

    def push_tag(self, version: Version, commit: str) -> None:
        """Tag *commit* on the remote; never moves a tag that names another one."""
        self._run("push", "origin", f"{commit}:refs/tags/{version.tag}", repeat=True)

    def delete_tag(self, version: Version) -> None:
        """Remove the tag of a version from the remote."""
        if version in self.released():
            self._run("push", "origin", f":refs/tags/{version.tag}", repeat=True)

    def fetch_tag(self, version: Version) -> str:
        """Fetch the release of a version and return its commit."""
        reference = f"refs/tags/{version.tag}"
        self._run("fetch", "--no-tags", "origin", reference, repeat=True)
        return self.commit("FETCH_HEAD")

    def fetch_commits(self, commits: Iterable[str]) -> None:
        """Fetch the commits the clone lacks."""
        lacking = [c for c in commits if not self._succeeds("cat-file", "-e", c)]
        if lacking:
            self._run("fetch", "--no-tags", "origin", *lacking, repeat=True)

    def pointer_head(self) -> str | None:
        """Fetch the branch of the pointers and return its commit, None without it."""
        reference = f"refs/heads/{POINTER_BRANCH}"
        if not self._run("ls-remote", "origin", reference, repeat=True):
            return None
        self._run("fetch", "--no-tags", "origin", reference, repeat=True)
        return self._run("rev-parse", "FETCH_HEAD")

    def read(self, commit: str, path: str) -> str | None:
        """Return a file of a commit, None without it."""
        if not self._succeeds("cat-file", "-e", f"{commit}:{path}"):
            return None
        return self._run("show", f"{commit}:{path}")

    def files(self, commit: str, folder: str) -> dict[str, str]:
        """Return the files below a folder of a commit: the id of each content."""
        entries = self._run("ls-tree", "-r", commit, "--", folder).splitlines()
        described = [entry.partition("\t") for entry in entries]
        return {path: about.split()[2] for about, _, path in described}

    def push_pointers(
        self, head: str | None, files: Mapping[str, str], message: str
    ) -> bool:
        """Commit *files* on *head* and push; False when the branch moved meanwhile."""
        entries = {
            line.partition("\t")[2]: line
            for line in (self._run("ls-tree", head).splitlines() if head else [])
        }
        for name, text in files.items():
            blob = self._run("hash-object", "-w", "--stdin", stdin=text.encode())
            entries[name] = f"100644 blob {blob}\t{name}"
        tree = self._run("mktree", stdin="\n".join(entries.values()).encode() + b"\n")
        parent = ["-p", head] if head else []
        commit = self._run(*_AUTHOR, "commit-tree", tree, *parent, "-m", message)
        try:
            self._run("push", "origin", f"{commit}:refs/heads/{POINTER_BRANCH}")
        except ReleaseError:
            if self.pointer_head() == head:
                raise
            return False
        return True
