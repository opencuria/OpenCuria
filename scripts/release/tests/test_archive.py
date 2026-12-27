"""Tests for the archive of a release."""

import re
import tarfile

import pytest

from release.archive import CONTENT, archive_name, write_archive
from release.tests.conftest import git
from release.tools import ReleaseError
from release.versions import Version
from repo_rules.repository import REPO_ROOT

VERSION = Version(1, 43)


def names(archive):
    with tarfile.open(archive) as tar:
        return [member.name for member in tar if not member.isdir()]


def test_the_archive_holds_what_a_host_needs_and_no_tests(world):
    archive = write_archive(VERSION, world.head, world.folder, world.root)

    assert archive.name == archive_name(VERSION) == "opencuria-1.43.tar.gz"
    files = {name.removeprefix("opencuria-1.43/") for name in names(archive)}
    assert {
        "install.sh",
        "installer/main.sh",
        "compose.yml",
        "compose.release.yml",
        "compose.public.yml",
        "compose.https.yml",
        "compose.preview-ports.yml",
        "Caddyfile",
        "backend/systemd/install-recovery-service.sh",
        "runner/VERSION",
        "runner/requirements-build.lock",
        "runner/requirements.lock",
        "runner/.env.example",
        "runner/src/main.py",
        "push-proxy/compose.yml",
        "push-proxy/compose.colocated.yml",
        "push-proxy/Caddyfile",
        "release-keys/active.pem",
        "compatibility.toml",
    } <= files
    assert {name.partition("/")[0] for name in files} == {
        re.sub(r"^:\(glob\)compose\*\.yml$", "compose.yml", entry).partition("/")[0]
        for entry in CONTENT
    } | {
        "compose.release.yml",
        "compose.public.yml",
        "compose.https.yml",
        "compose.preview-ports.yml",
    }
    assert not [name for name in files if "/tests/" in name or name.endswith(".pyc")]


def test_the_runner_and_the_scripts_keep_what_they_need_to_run(world):
    archive = write_archive(VERSION, world.head, world.folder, world.root)

    with tarfile.open(archive) as tar:
        version = tar.extractfile("opencuria-1.43/runner/VERSION")
        assert version is not None
        assert version.read() == b"1.43\n"
        script = tar.getmember("opencuria-1.43/install.sh")
    assert (script.mode, script.uid, script.gid) == (0o755, 0, 0)


def test_the_same_commit_gives_the_same_bytes_whatever_lies_around(world, tmp_path):
    first = write_archive(VERSION, world.head, world.folder, world.root).read_bytes()
    (world.root / "installer/leftover.sh").write_text("secret")
    (world.root / "install.sh").write_text("changed")
    git(world.root, "config", "tar.umask", "0")

    assert (
        write_archive(VERSION, world.head, tmp_path, world.root).read_bytes() == first
    )


def test_a_commit_without_a_needed_file_is_no_release(world):
    git(world.root, "rm", "-q", "compatibility.toml")

    with pytest.raises(ReleaseError, match=r"compatibility\.toml"):
        write_archive(VERSION, world.commit(), world.folder, world.root)


def test_the_archive_has_every_entry_the_installer_copies_from_a_source():
    text = (REPO_ROOT / "install.sh").read_text()
    entries: list[str] = []
    for variable in ("RELEASE_ENTRIES", "RELEASE_ENTRIES_OPTIONAL"):
        (found,) = re.findall(rf"^{variable}=\(([^)]+)\)", text, re.M)
        entries += found.split()

    def covered(entry):
        return any(
            re.fullmatch(pattern.removeprefix(":(glob)").replace("*", ".*"), entry)
            or pattern.startswith(f"{entry}/")
            for pattern in CONTENT
        )

    assert [entry for entry in entries if not covered(entry)] == []
