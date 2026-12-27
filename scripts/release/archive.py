"""The files of a release: what a host needs of a commit, as one archive.

git writes it from the commit, never from the working tree: the same commit and
version give the same bytes, and nothing untracked gets in.
"""

from __future__ import annotations

import gzip
from pathlib import Path

from release.tools import run
from release.versions import Version
from repo_rules.repository import REPO_ROOT

#: What goes into the archive; install.sh (RELEASE_ENTRIES) names the same. A path
#: that is gone fails the release.
CONTENT = (
    "install.sh",
    "installer",
    ":(glob)compose*.yml",
    "Caddyfile",
    "backend/systemd",
    "runner/src",
    "runner/systemd",
    "runner/requirements-build.lock",
    "runner/requirements.lock",
    "runner/.env.example",
    "push-proxy/compose.yml",
    "push-proxy/compose.colocated.yml",
    "push-proxy/Caddyfile",
    "release-keys",
    "compatibility.toml",
)


def archive_name(version: Version) -> str:
    """Return the name of the archive among the files of its release."""
    return f"opencuria-{version}.tar.gz"


def write_archive(
    version: Version, commit: str, directory: Path, root: Path = REPO_ROOT
) -> Path:
    """Write the archive of *commit* and return it.

    ``runner/VERSION`` tells the runner which version it is.
    """
    top = f"opencuria-{version}/"
    tar = run(
        [
            "git",
            "-c",
            "tar.umask=0022",
            "archive",
            "--format=tar",
            f"--prefix={top}",
            f"--add-virtual-file={top}runner/VERSION:{version}\n",
            commit,
            "--",
            *CONTENT,
        ],
        root=root,
    )
    path = directory / archive_name(version)
    path.write_bytes(gzip.compress(tar, mtime=0))
    return path
