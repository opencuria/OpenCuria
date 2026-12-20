"""Invalid Computer Use runtimes are set aside and replaced once."""

from __future__ import annotations

import hashlib
import io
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


def test_a_changed_file_is_set_aside_and_replaced(tmp_path, installed):
    final, stages = installed
    found = _change(final / "server.js", b"server.jt\n")

    assert _install(tmp_path, final) == f"invalid hash_mismatch server.js {found}\n"

    package.verify(final, _hashes())
    (aside,) = final.parent.glob(package.SET_ASIDE_PREFIX + "*")
    assert (aside / "server.js").read_bytes() == b"server.jt\n"
    assert len(stages) == 1
    assert not stages[0].exists()


def test_only_the_latest_set_aside_runtime_is_kept(tmp_path, installed):
    final, _stages = installed
    _change(final / "server.js", b"first\n")
    _install(tmp_path, final)
    (first,) = final.parent.glob(package.SET_ASIDE_PREFIX + "*")
    _change(final / "worker.js", b"second\n")

    assert _install(tmp_path, final).startswith("invalid hash_mismatch worker.js ")

    (second,) = final.parent.glob(package.SET_ASIDE_PREFIX + "*")
    assert second != first


def test_a_linked_runtime_is_replaced_without_following_it(tmp_path, installed):
    final, _stages = installed
    elsewhere = tmp_path / "elsewhere"
    # Moving a directory to another parent needs write access to it (its "..").
    final.chmod(0o755)
    final.rename(elsewhere)
    elsewhere.chmod(0o555)
    final.symlink_to(elsewhere, target_is_directory=True)

    assert _install(tmp_path, final) == "invalid wrong_type - -\n"

    assert not final.is_symlink()
    package.verify(final, _hashes())
    package.verify(elsewhere, _hashes())


def test_a_node_that_does_not_run_is_replaced(tmp_path, installed):
    final, _stages = installed
    (final / "node").chmod(0o444)

    assert _install(tmp_path, final) == "invalid version_mismatch node -\n"
    package.verify(final, _hashes())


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
    assert len(list(final.parent.glob(package.SET_ASIDE_PREFIX + "*"))) == 1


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
    async def put_archive(self, instance_id: str, path: str, data: bytes) -> None:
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
        "event": "runtime_artifact_repair_failed",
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
