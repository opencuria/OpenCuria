"""Invalid Computer Use runtimes are set aside and replaced once."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import sys
import uuid
from contextlib import redirect_stdout
from pathlib import Path

import pytest
import structlog
from typing_extensions import override

from src.runtime.artifacts import computer_use_artifact as package
from src.runtime.artifacts.manager import (
    RuntimeArtifactManager,
    _ComputerUsePackage,
    _Target,
)
from src.runtime.artifacts.spec import GUEST_EXIT_DAMAGED, ArtifactDamagedError
from src.runtime.base import GuestCommand
from src.runtime.guest_paths import guest_temp_path
from tests.support.local_runtime import run_guest_command
from tests.support.runtime import FakeRuntime, running, runtime_of

_NODE = b"#!/bin/sh\necho v22.23.2\n"


def _contents(name: str) -> bytes:
    return _NODE if name == "node" else f"{name}\n".encode()


def _write_runtime(root: Path, contents=_contents) -> None:
    """Write every runtime file read-only into the existing directory *root*."""
    for name in sorted(package.FILES):
        (root / name).write_bytes(contents(name))
        (root / name).chmod(0o555 if name in {"node", "opencuria-cua"} else 0o444)
    root.chmod(0o555)


def _hashes() -> dict[str, str]:
    return {name: hashlib.sha256(_contents(name)).hexdigest() for name in package.FILES}


def _request(tmp_path: Path) -> package._GuestRequest:
    return package._GuestRequest(
        "install",
        tmp_path / "runtimes",
        tmp_path / "node.tar.xz",
        tmp_path / "bundle.tar.gz",
        "linux-x64",
        "0" * 64,
        _hashes(),
    )


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """A verified runtime; every fresh copy is the intact fixture runtime."""
    stages: list[Path] = []

    def fill(stage: Path, _final: Path, request: package._GuestRequest) -> None:
        stages.append(stage)
        _write_runtime(stage)
        package.verify(stage, request.hashes)

    monkeypatch.setattr(package, "_fill_stage", fill)
    parent = tmp_path / "runtimes" / "computer-use"
    final = parent / package.VERSION
    final.mkdir(parents=True)
    _write_runtime(final)
    return final, stages


def _install(tmp_path: Path, final: Path) -> str:
    report = io.StringIO()
    with redirect_stdout(report):
        package._install(_request(tmp_path), final.parent, final)
    return report.getvalue()


def _change(path: Path, data: bytes) -> str:
    path.parent.chmod(0o755)
    path.chmod(0o644)
    path.write_bytes(data)
    path.chmod(0o444)
    path.parent.chmod(0o555)
    return hashlib.sha256(data).hexdigest()


def test_a_valid_runtime_stays_untouched(tmp_path, installed):
    final, stages = installed
    inode = final.stat().st_ino

    assert _install(tmp_path, final) == ""

    assert final.stat().st_ino == inode
    assert stages == []
    assert not list(final.parent.glob(package.SET_ASIDE_PREFIX + "*"))


def _set_aside(final: Path) -> list[Path]:
    return sorted(final.parent.glob(package.SET_ASIDE_PREFIX + "*"))


def test_a_changed_file_is_set_aside_replaced_and_deleted(tmp_path, installed):
    final, stages = installed
    found = _change(final / "server.js", b"server.jt\n")

    with (final / "server.js").open("rb") as old:
        report = _install(tmp_path, final)

        # The changed file moved with its tree, was never written, then deleted.
        assert os.fstat(old.fileno()).st_nlink == 0
        assert old.read() == b"server.jt\n"

    assert report == f"invalid hash_mismatch server.js {found}\n"
    package.verify(final, _hashes())
    assert not _set_aside(final)
    assert len(stages) == 1
    assert not stages[0].exists()


@pytest.mark.parametrize("prefix", [package.SET_ASIDE_PREFIX, package.STAGE_PREFIX])
def test_leftover_runtimes_go_on_the_next_run_unfollowed(tmp_path, installed, prefix):
    final, stages = installed
    inode = final.stat().st_ino
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("keep")
    outside.chmod(0o555)
    final.with_name(prefix + "link").symlink_to(outside)
    earlier = final.with_name(prefix + "tree")
    earlier.mkdir()
    _write_runtime(earlier)

    assert _install(tmp_path, final) == ""

    assert not list(final.parent.glob(prefix + "*"))
    assert (final.stat().st_ino, stages) == (inode, [])
    assert (outside / "keep").read_text() == "keep"
    assert outside.stat().st_mode & 0o777 == 0o555


def test_a_set_aside_runtime_still_in_use_goes_on_the_next_run(
    tmp_path, installed, monkeypatch
):
    final, _stages = installed
    found = _change(final / "worker.js", b"worker.jt\n")
    discard = package._discard

    def in_use(path: Path) -> None:
        if path.name.startswith(package.SET_ASIDE_PREFIX):
            raise PermissionError(13, "in use")
        discard(path)

    monkeypatch.setattr(package, "_discard", in_use)

    assert _install(tmp_path, final) == f"invalid hash_mismatch worker.js {found}\n"

    package.verify(final, _hashes())
    (aside,) = _set_aside(final)
    assert (aside / "worker.js").read_bytes() == b"worker.jt\n"
    inode = final.stat().st_ino
    monkeypatch.setattr(package, "_discard", discard)

    assert _install(tmp_path, final) == ""

    assert not _set_aside(final)
    assert final.stat().st_ino == inode


@pytest.mark.parametrize("kind", ["symlink", "file"])
def test_a_runtime_of_the_wrong_type_is_replaced_without_following_it(
    tmp_path, installed, kind
):
    final, _stages = installed
    elsewhere = tmp_path / "elsewhere"
    # Moving a directory to another parent needs write access to it (its "..").
    final.chmod(0o755)
    final.rename(elsewhere)
    elsewhere.chmod(0o555)
    if kind == "symlink":
        final.symlink_to(elsewhere, target_is_directory=True)
    else:
        final.write_text("not a runtime")

    assert _install(tmp_path, final) == "invalid wrong_type - -\n"

    assert not final.is_symlink()
    package.verify(final, _hashes())
    package.verify(elsewhere, _hashes())
    assert not _set_aside(final)


def test_a_linked_runtime_directory_is_still_refused(tmp_path, installed, monkeypatch):
    final, stages = installed
    parent = final.parent
    moved = tmp_path / "moved-computer-use"
    parent.rename(moved)
    parent.symlink_to(moved, target_is_directory=True)
    _change(moved / package.VERSION / "server.js", b"changed\n")
    inode = (moved / package.VERSION).stat().st_ino
    request = _request(tmp_path)
    monkeypatch.setattr(
        package.sys,
        "argv",
        [
            "installer",
            "install",
            str(request.root),
            str(request.node_source),
            str(request.bundle_source),
            request.platform,
            request.bundle_digest,
            json.dumps(request.hashes),
        ],
    )

    with pytest.raises(ValueError, match="Unsafe runtime directory"):
        package.guest_main()

    assert [p.name for p in moved.iterdir()] == [package.VERSION]
    assert (moved / package.VERSION).stat().st_ino == inode
    assert stages == []


@pytest.mark.asyncio
async def test_a_running_program_keeps_its_replaced_runtime(tmp_path, installed):
    final, _stages = installed
    started = tmp_path / "started"
    node = final / "node"
    final.chmod(0o755)
    node.unlink()
    node.write_text(f'#!/bin/sh\n: > "{started}"\nsleep 1\necho alive\n')
    node.chmod(0o555)
    final.chmod(0o555)
    running = await asyncio.create_subprocess_exec(
        str(node), stdout=asyncio.subprocess.PIPE
    )
    try:
        for _ in range(1000):
            if started.exists():
                break
            await asyncio.sleep(0.01)
        assert started.exists()

        report = await asyncio.to_thread(_install, tmp_path, final)

        assert report.startswith("invalid hash_mismatch node ")
        output, _ = await asyncio.wait_for(running.communicate(), 10)
        assert (running.returncode, output) == (0, b"alive\n")
        package.verify(final, _hashes())
        assert not _set_aside(final)
    finally:
        if running.returncode is None:
            running.kill()
            await running.wait()


def test_a_node_that_does_not_run_is_replaced(tmp_path, installed):
    final, _stages = installed
    (final / "node").chmod(0o444)

    assert _install(tmp_path, final) == "invalid version_mismatch node -\n"
    package.verify(final, _hashes())


#: Runs the real guest installer; a fresh copy comes from the template tree in
#: argv[1] instead of the Node archive, and desktop packages are not checked.
_GUEST_DRIVER = """\
import shutil
import sys
from pathlib import Path

from src.runtime.artifacts import computer_use_artifact as package

template = Path(sys.argv.pop(1))


def fill(stage, _final, request):
    for path in sorted(template.iterdir()):
        shutil.copy2(path, stage / path.name)
    stage.chmod(0o555)
    package.verify(stage, request.hashes)


package._fill_stage = fill
package._check_runtime = lambda **_: None
try:
    package.guest_main()
except package.DamagedInstallationError:
    raise SystemExit(package.EXIT_DAMAGED) from None
"""


@pytest.mark.asyncio
async def test_concurrent_installers_both_end_with_a_valid_runtime(tmp_path, installed):
    final, _stages = installed
    template = tmp_path / "template"
    template.mkdir()
    _write_runtime(template)
    _change(final / "linux.py", b"damaged\n")
    request = _request(tmp_path)
    argv = [
        sys.executable,
        "-c",
        _GUEST_DRIVER,
        str(template),
        "install",
        str(request.root),
        str(request.node_source),
        str(request.bundle_source),
        request.platform,
        request.bundle_digest,
        json.dumps(request.hashes),
    ]
    runner_root = Path(package.__file__).parents[3]

    results = await asyncio.gather(
        *(run_guest_command(argv, cwd=runner_root) for _ in range(2))
    )

    assert [result.returncode for result in results] == [0, 0]
    reports = sorted(result.stdout.count("invalid ") for result in results)
    assert reports == [0, 1]
    package.verify(final, _hashes())
    assert not _set_aside(final)
    assert not list(final.parent.glob(".cua-stage-*"))


def test_an_invalid_fresh_copy_fails_once_as_damaged(tmp_path, installed, monkeypatch):
    final, _stages = installed
    _change(final / "manifest.json", b"{}")
    stages: list[Path] = []

    def broken_fill(stage: Path, _final: Path, request) -> None:
        stages.append(stage)
        _write_runtime(
            stage, lambda name: b"damaged" if name == "node" else _contents(name)
        )
        package.verify(stage, request.hashes)

    monkeypatch.setattr(package, "_fill_stage", broken_fill)

    with pytest.raises(package.DamagedInstallationError):
        _install(tmp_path, final)

    assert len(stages) == 1
    assert not stages[0].exists()
    assert not final.exists()
    assert not _set_aside(final)


def test_a_published_copy_whose_node_fails_is_damaged(tmp_path, installed, monkeypatch):
    final, _stages = installed
    _change(final / "NOTICES.txt", b"changed\n")
    monkeypatch.setattr(package, "_run_node", _refuse_node)

    with pytest.raises(package.DamagedInstallationError):
        _install(tmp_path, final)


def _refuse_node(_final: Path) -> None:
    raise OSError(8, "Exec format error")


def test_a_runtime_that_cannot_be_renamed_aside_is_damaged(
    tmp_path, installed, monkeypatch
):
    final, stages = installed
    _change(final / "server.js", b"changed\n")

    def refuse(_source: Path, _destination: Path) -> None:
        raise PermissionError(13, "in use")

    monkeypatch.setattr(package, "_move", refuse)

    with pytest.raises(package.DamagedInstallationError):
        _install(tmp_path, final)

    assert (final / "server.js").read_bytes() == b"changed\n"
    assert stages == []


@pytest.mark.parametrize(
    ("change", "reason", "relative"),
    [
        ("missing", "missing_file", "NOTICES.txt"),
        ("extra", "extra_file", "-"),
        ("writable", "wrong_mode", "-"),
        ("link", "wrong_type", "server.js"),
        ("hardlink", "wrong_type", "server.js"),
    ],
)
def test_verification_names_how_the_runtime_differs(
    tmp_path, installed, change, reason, relative
):
    final, _stages = installed
    final.chmod(0o755)
    if change == "missing":
        (final / "NOTICES.txt").unlink()
    elif change == "extra":
        (final / "extra").write_text("x")
    elif change == "link":
        (final / "server.js").unlink()
        (final / "server.js").symlink_to(final / "worker.js")
    elif change == "hardlink":
        (tmp_path / "second").hardlink_to(final / "server.js")
    if change != "writable":
        final.chmod(0o555)

    with pytest.raises(package.InvalidInstallationError) as invalid:
        package.verify(final, _hashes())

    assert (invalid.value.reason, invalid.value.relative) == (reason, relative)


class _DamagedGuest(FakeRuntime):
    """A guest whose installer reports a damaged runtime it could not replace."""

    def __init__(self, output: str) -> None:
        self.output = output
        self.commands: list[list[str]] = []

    @override
    async def _run_command(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        self.commands.append(command.argv)
        if command.argv[3:4] == ["install"]:
            return GUEST_EXIT_DAMAGED, self.output
        return 0, ""

    @override
    async def _extract_archive(self, instance_id: str, path: str, data: bytes) -> None:
        return None


@pytest.mark.asyncio
async def test_the_manager_reports_a_runtime_it_cannot_replace(tmp_path):
    hashes = _hashes()
    found = "cd" * 32
    runtime = _DamagedGuest(f"invalid hash_mismatch server.js {found}\n")
    manager = RuntimeArtifactManager(
        running("guest"), runtime_of(runtime), tmp_path / "state"
    )
    workspace_id = uuid.uuid4()
    node = tmp_path / "node.tar.xz"
    node.write_bytes(b"node")
    target = _Target(workspace_id, "guest", runtime, "linux-x64")
    upload = _ComputerUsePackage(
        "linux-x64",
        "0" * 64,
        hashes,
        (guest_temp_path("cua-node"), guest_temp_path("cua-bundle")),
    )

    with (
        structlog.testing.capture_logs() as logs,
        pytest.raises(ArtifactDamagedError),
    ):
        await manager._install_computer_use(target, node, upload)

    (failed,) = [entry for entry in logs if entry["log_level"] == "warning"]
    assert failed == {
        "event": "runtime_artifact_replace_failed",
        "log_level": "warning",
        "workspace_id": str(workspace_id),
        "artifact_id": "computer-use",
        "version": package.VERSION,
        "platform": "linux-x64",
        "reason": "hash_mismatch",
        "file": "server.js",
        "expected_sha256": hashes["server.js"],
        "found_sha256": found,
    }
