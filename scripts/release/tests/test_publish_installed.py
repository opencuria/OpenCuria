"""The real installer finds, checks and unpacks what CI publishes."""

import pytest

from release.tests.conftest import git
from release.versions import required
from release.withdraw import withdraw
from repo_rules.repository import run_program

# install.sh without its last line, which starts it: its own functions choose,
# download and check a release for a host with the version INSTALLED.
SCRIPT = """
set -Eeuo pipefail
source <(sed '$d' "$1/install.sh")
VERSION="$2" INSTALLED="$3" INSTALL_DIR="$4/host" WORK_DIR="$4/work"
RELEASE_POINTERS="file://$4/pointers" RELEASE_FILES="file://$4/files"
mkdir -p "${INSTALL_DIR}" "${WORK_DIR}"
require_openssl
fetch_pointer "$(channel_of "${VERSION}")"
choose_release "${INSTALLED}"
fetch_release "${TARGET_VERSION}" "$1/release-keys"
printf '%s %s' "${TARGET_VERSION}" "$(cat "${TARGET_DIR}/runner/VERSION")"
"""


@pytest.fixture
def mirror(world, tmp_path):
    """Serve the published releases and the pointers as files."""

    def write():
        for tag, release in world.visible().items():
            folder = tmp_path / "files" / tag
            folder.mkdir(parents=True, exist_ok=True)
            for asset in release["assets"]:
                content = world.github.contents[asset["id"]]
                (folder / asset["name"]).write_bytes(content)
        (tmp_path / "pointers").mkdir(exist_ok=True)
        for name in git(world.origin, "ls-tree", "--name-only", "releases").split():
            text = git(world.origin, "show", f"releases:{name}")
            (tmp_path / "pointers" / name).write_text(text)
        return tmp_path

    return write


def install(world, folder, version, installed=""):
    """Return what the installer got, or why it refused."""
    argv = ["bash", "-c", SCRIPT, "bash", str(world.root), version, installed]
    result = run_program([*argv, str(folder)])
    if result.returncode == 0:
        return result.stdout.decode()
    return result.stderr.decode().strip()


def test_the_installer_accepts_every_release_ci_publishes(world, mirror):
    for channel, major in [("main", 1), ("dev", 1), ("main", 1), ("main", 2)]:
        world.release(channel, major=major)
    folder = mirror()

    assert install(world, folder, "latest") == "2.0 2.0"
    assert install(world, folder, "dev") == "1.1-dev.1 1.1-dev.1"
    assert install(world, folder, "1.0") == "1.0 1.0"
    # Over the last release of the major version before it.
    assert install(world, folder, "latest", "1.0") == "1.1 1.1"
    assert install(world, folder, "latest", "1.1") == "2.0 2.0"


def test_the_installer_leaves_a_withdrawn_release(world, mirror):
    world.release("main")
    world.release("main")
    withdraw(world.project, required("1.1"), "Broken")
    folder = mirror()

    assert install(world, folder, "latest") == "1.0 1.0"
    assert "1.1 was withdrawn" in install(world, folder, "1.1")
    refused = install(world, folder, "latest", "1.1")
    assert "1.1 was withdrawn; the next release will replace it" in refused


def test_the_installer_refuses_files_somebody_changed(world, mirror):
    world.release("main")
    folder = mirror()
    manifest = folder / "files/v1.0/release.json"
    manifest.write_text(manifest.read_text().replace("ghcr.io", "evil.example"))

    assert "The signature of OpenCuria 1.0 is not valid" in install(
        world, folder, "latest"
    )
