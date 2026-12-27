"""The Claude guest installer replaces an invalid binary once, under its lock."""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import uuid
from pathlib import Path

import pytest

from src.runtime.artifacts import codex_artifact, computer_use_artifact
from src.runtime.artifacts import spec as artifacts
from tests.runtime.artifacts.claude_fixtures import (
    fake_claude_release,
    guest_script,
)
from tests.support.local_runtime import run_guest_command, run_guest_command_sync

GUEST_PATH = "/usr/bin:/bin"


def _install(
    tmp_path: Path, binary: str = "claude", token: str = ""
) -> tuple[int, str]:
    """Upload the fake release again and run the installer; return its result."""
    source, digest, _log = fake_claude_release(tmp_path)
    return guest_script(
        artifacts.GUEST_INSTALLER,
        str(source),
        digest,
        "2.1.354",
        ".claude-stage-" + (token or uuid.uuid4().hex),
        str(tmp_path / "guest" / "runtimes"),
        binary,
    )


def _version_dir(tmp_path: Path) -> Path:
    return tmp_path / "guest" / "runtimes" / "claude-agent" / "2.1.354"


def _flip_bit(path: Path, offset: int = 3) -> str:
    """Flip one bit like a failing memory cell; return the new SHA-256."""
    path.chmod(0o755)
    with path.open("r+b") as stream:
        stream.seek(offset)
        byte = stream.read(1)[0]
        stream.seek(offset)
        stream.write(bytes([byte ^ 0x10]))
    path.chmod(0o555)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _refusing_tool(tmp_path: Path, name: str, refused: str) -> Path:
    """A PATH directory whose *name* fails for arguments matching *refused*."""
    tools = tmp_path / "tools"
    tools.mkdir(exist_ok=True)
    real = shutil.which(name, path=GUEST_PATH)
    assert real is not None
    tool = tools / name
    tool.write_text(
        "#!/bin/sh\n"
        'for argument in "$@"; do\n'
        f'    case "$argument" in {refused}) exit 1 ;; esac\n'
        "done\n"
        f'exec {real} "$@"\n'
    )
    tool.chmod(0o755)
    return tools


@pytest.mark.parametrize("binary", ["claude", "claude.exe"])
def test_a_flipped_bit_is_set_aside_replaced_and_deleted(tmp_path, binary):
    assert _install(tmp_path, binary) == (0, "2.1.354\n")
    final = _version_dir(tmp_path) / binary
    pinned = hashlib.sha256(final.read_bytes()).hexdigest()
    size, inode = final.stat().st_size, final.stat().st_ino
    damaged = _flip_bit(final)
    damaged_bytes = final.read_bytes()

    with final.open("rb") as old:
        code, output = _install(tmp_path, binary)

        # The old inode was renamed, never written, and its last link is gone.
        status = os.fstat(old.fileno())
        assert (status.st_ino, status.st_size, status.st_nlink) == (inode, size, 0)
        assert old.read() == damaged_bytes

    assert (code, output) == (
        0,
        f"invalid hash_mismatch {binary} {damaged}\n2.1.354\n",
    )
    assert hashlib.sha256(final.read_bytes()).hexdigest() == pinned
    assert final.stat().st_ino != inode
    assert [p.name for p in _version_dir(tmp_path).iterdir()] == [binary]
    assert guest_script(
        artifacts.GUEST_VERIFY,
        str(tmp_path / "guest" / "runtimes"),
        pinned,
        "2.1.354",
        binary,
    ) == (0, "2.1.354\n")


def test_a_valid_binary_stays_untouched_and_nothing_is_reported(tmp_path):
    assert _install(tmp_path) == (0, "2.1.354\n")
    final = _version_dir(tmp_path) / "claude"
    inode = final.stat().st_ino
    log = tmp_path / "invocations.log"
    log.unlink()

    assert _install(tmp_path) == (0, "2.1.354\n")

    assert final.stat().st_ino == inode
    assert [p.name for p in _version_dir(tmp_path).iterdir()] == ["claude"]
    assert log.read_text().splitlines() == [str(final)]


@pytest.mark.parametrize("kind", ["file link", "directory link", "directory"])
def test_a_wrong_type_is_replaced_without_following_a_link(tmp_path, kind):
    assert _install(tmp_path) == (0, "2.1.354\n")
    final = _version_dir(tmp_path) / "claude"
    final.unlink()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "inside").write_text("keep")
    if kind == "file link":
        final.symlink_to(outside / "inside")
    elif kind == "directory link":
        final.symlink_to(outside, target_is_directory=True)
    else:
        final.mkdir()
        (final / "inside").write_text("damaged")

    assert _install(tmp_path) == (0, "invalid wrong_type claude -\n2.1.354\n")

    assert final.is_file()
    assert not final.is_symlink()
    assert [p.name for p in outside.iterdir()] == ["inside"]
    assert (outside / "inside").read_text() == "keep"
    assert [p.name for p in _version_dir(tmp_path).iterdir()] == ["claude"]


def test_a_symlink_in_the_directory_path_is_still_refused(tmp_path):
    assert _install(tmp_path) == (0, "2.1.354\n")
    version_dir = _version_dir(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    version_dir.rename(elsewhere)
    version_dir.symlink_to(elsewhere, target_is_directory=True)
    inode = (elsewhere / "claude").stat().st_ino
    _flip_bit(elsewhere / "claude")

    assert _install(tmp_path) == (3, "")

    assert [p.name for p in elsewhere.iterdir()] == ["claude"]
    assert (elsewhere / "claude").stat().st_ino == inode


def test_a_linked_install_lock_is_refused(tmp_path):
    assert _install(tmp_path) == (0, "2.1.354\n")
    lock = _version_dir(tmp_path).parent / ".install-lock"
    lock.unlink()
    target = tmp_path / "lock-target"
    target.write_text("keep")
    lock.symlink_to(target)

    assert _install(tmp_path) == (3, "")
    assert target.read_text() == "keep"


def test_an_invalid_fresh_copy_fails_without_a_second_attempt(tmp_path):
    root = tmp_path / "guest" / "runtimes"
    version_dir = _version_dir(tmp_path)
    version_dir.mkdir(parents=True)
    final = version_dir / "claude"
    final.write_bytes(b"damaged")
    final.chmod(0o555)
    # Pinned bytes that still fail: the release answers another version.
    source, digest, log = fake_claude_release(tmp_path, version="2.1.999")
    token = uuid.uuid4().hex

    code, output = guest_script(
        artifacts.GUEST_INSTALLER,
        str(source),
        digest,
        "2.1.354",
        ".claude-stage-" + token,
        str(root),
        "claude",
    )

    damaged = hashlib.sha256(b"damaged").hexdigest()
    assert (code, output) == (
        artifacts.GUEST_EXIT_DAMAGED,
        f"invalid hash_mismatch claude {damaged}\n",
    )
    assert log.read_text().splitlines() == [str(version_dir / f".claude-stage-{token}")]
    # The fresh copy and the set-aside one are both gone.
    assert not list(version_dir.iterdir())
    assert not source.exists()

    source, digest, log = fake_claude_release(tmp_path, version="2.1.999")
    assert guest_script(
        artifacts.GUEST_INSTALLER,
        str(source),
        digest,
        "2.1.354",
        ".claude-stage-" + uuid.uuid4().hex,
        str(root),
        "claude",
    ) == (artifacts.GUEST_EXIT_DAMAGED, "")


def test_a_binary_that_cannot_be_renamed_aside_fails_cleanly(tmp_path):
    """Windows refuses to rename a running program; nothing is deleted then."""
    assert _install(tmp_path) == (0, "2.1.354\n")
    final = _version_dir(tmp_path) / "claude"
    damaged = _flip_bit(final)
    tools = _refusing_tool(tmp_path, "mv", "*")
    source, digest, _log = fake_claude_release(tmp_path)

    result = run_guest_command_sync(
        [
            "sh",
            "-c",
            artifacts.GUEST_INSTALLER,
            "opencuria-test",
            str(source),
            digest,
            "2.1.354",
            ".claude-stage-" + uuid.uuid4().hex,
            str(tmp_path / "guest" / "runtimes"),
            "claude",
        ],
        env={"PATH": f"{tools}:{GUEST_PATH}"},
    )

    assert (result.returncode, result.stdout) == (
        artifacts.GUEST_EXIT_DAMAGED,
        f"invalid hash_mismatch claude {damaged}\n",
    )
    assert hashlib.sha256(final.read_bytes()).hexdigest() == damaged
    assert [p.name for p in _version_dir(tmp_path).iterdir()] == ["claude"]
    assert not source.exists()


def test_a_set_aside_copy_that_cannot_be_deleted_yet_goes_on_the_next_run(tmp_path):
    """Windows keeps a running program's file; the next start deletes it."""
    assert _install(tmp_path) == (0, "2.1.354\n")
    final = _version_dir(tmp_path) / "claude"
    pinned = hashlib.sha256(final.read_bytes()).hexdigest()
    damaged = _flip_bit(final)
    tools = _refusing_tool(tmp_path, "rm", "*/.claude-corrupt-*")
    source, digest, _log = fake_claude_release(tmp_path)
    token = uuid.uuid4().hex

    result = run_guest_command_sync(
        [
            "sh",
            "-c",
            artifacts.GUEST_INSTALLER,
            "opencuria-test",
            str(source),
            digest,
            "2.1.354",
            ".claude-stage-" + token,
            str(tmp_path / "guest" / "runtimes"),
            "claude",
        ],
        env={"PATH": f"{tools}:{GUEST_PATH}"},
    )

    assert (result.returncode, result.stdout) == (
        0,
        f"invalid hash_mismatch claude {damaged}\n2.1.354\n",
    )
    assert hashlib.sha256(final.read_bytes()).hexdigest() == pinned
    aside = _version_dir(tmp_path) / f".claude-corrupt-{token}"
    assert hashlib.sha256(aside.read_bytes()).hexdigest() == damaged
    inode = final.stat().st_ino

    # The next start only verifies an intact binary.
    verified = guest_script(
        artifacts.GUEST_VERIFY,
        str(tmp_path / "guest" / "runtimes"),
        digest,
        "2.1.354",
        "claude",
    )

    assert verified == (0, "2.1.354\n")
    assert [p.name for p in _version_dir(tmp_path).iterdir()] == ["claude"]
    assert final.stat().st_ino == inode


@pytest.mark.parametrize("prefix", [".claude-corrupt-", ".claude-stage-"])
def test_what_earlier_attempts_left_is_deleted_without_following_links(
    tmp_path, prefix
):
    assert _install(tmp_path) == (0, "2.1.354\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("keep")
    version_dir = _version_dir(tmp_path)
    (version_dir / f"{prefix}link").symlink_to(outside)
    (version_dir / f"{prefix}file").write_text("cut o")
    (version_dir / f"{prefix}tree").mkdir()
    (version_dir / f"{prefix}tree" / "claude").write_text("old")

    assert _install(tmp_path) == (0, "2.1.354\n")

    assert [p.name for p in version_dir.iterdir()] == ["claude"]
    assert (outside / "keep").read_text() == "keep"


@pytest.mark.asyncio
async def test_a_running_program_keeps_its_replaced_binary(tmp_path):
    assert await asyncio.to_thread(_install, tmp_path) == (0, "2.1.354\n")
    final = _version_dir(tmp_path) / "claude"
    started = tmp_path / "started"
    final.chmod(0o755)
    final.write_text(f'#!/bin/sh\n: > "{started}"\nsleep 1\necho alive\n')
    final.chmod(0o555)
    running = await asyncio.create_subprocess_exec(
        str(final), stdout=asyncio.subprocess.PIPE
    )
    try:
        for _ in range(1000):
            if started.exists():
                break
            await asyncio.sleep(0.01)
        assert started.exists()

        assert (await asyncio.to_thread(_install, tmp_path))[0] == 0

        output, _ = await asyncio.wait_for(running.communicate(), 10)
        assert (running.returncode, output) == (0, b"alive\n")
        assert [p.name for p in _version_dir(tmp_path).iterdir()] == ["claude"]
    finally:
        if running.returncode is None:
            running.kill()
            await running.wait()


@pytest.mark.asyncio
async def test_concurrent_installers_both_end_with_a_valid_binary(tmp_path):
    assert await asyncio.to_thread(_install, tmp_path) == (0, "2.1.354\n")
    final = _version_dir(tmp_path) / "claude"
    pinned = hashlib.sha256(final.read_bytes()).hexdigest()
    _flip_bit(final)
    release, digest, _log = fake_claude_release(tmp_path)
    sources = [release.with_name(f"upload-{index}") for index in range(2)]
    for source in sources:
        shutil.copyfile(release, source)

    results = await asyncio.gather(
        *(
            run_guest_command(
                [
                    "sh",
                    "-c",
                    artifacts.GUEST_INSTALLER,
                    "opencuria-test",
                    str(source),
                    digest,
                    "2.1.354",
                    ".claude-stage-" + uuid.uuid4().hex,
                    str(tmp_path / "guest" / "runtimes"),
                    "claude",
                ]
            )
            for source in sources
        )
    )

    assert [result.returncode for result in results] == [0, 0]
    reports = sorted(result.stdout.count("invalid ") for result in results)
    assert reports == [0, 1]
    assert hashlib.sha256(final.read_bytes()).hexdigest() == pinned
    assert [p.name for p in _version_dir(tmp_path).iterdir()] == ["claude"]


def test_every_guest_installer_reports_damage_with_one_exit_status():
    assert artifacts.GUEST_EXIT_DAMAGED == codex_artifact.EXIT_DAMAGED
    assert artifacts.GUEST_EXIT_DAMAGED == computer_use_artifact.EXIT_DAMAGED
    assert artifacts.GUEST_EXIT_DAMAGED not in {0, 2, 3, 4, 5, 6, 8}
