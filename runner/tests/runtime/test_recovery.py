"""Recovery evidence: live disk helpers on the host fence crashed operations."""

from __future__ import annotations

import ctypes
import multiprocessing
import os
from multiprocessing.connection import Connection
from pathlib import Path

import pytest

from src.runtime import recovery
from src.runtime.recovery import (
    RecoveryConflictError,
    _disk_helper_active,
    _helper_may_act,
    disk_helpers_active,
)


def _process(proc: Path, pid: int, name: str, stat: str | None) -> Path:
    """Write a fake /proc/<pid> with a comm and (optionally) a stat file."""
    folder = proc / str(pid)
    folder.mkdir(parents=True)
    (folder / "comm").write_text(f"{name}\n")
    if stat is not None:
        (folder / "stat").write_text(stat)
    return folder / "comm"


@pytest.mark.parametrize(
    ("name", "stat", "active"),
    [
        ("qemu-img", "42 (qemu-img) S 1 42 42 0", True),
        ("qemu-img", "42 (qemu-img) D 1 42 42 0", True),
        ("guestfish", "42 (guestfish) Z 1 42 42 0", False),
        ("mkisofs", "42 (mkisofs) X 1", False),
        ("genisoimage", "42 (genisoimage) x 1", False),
        # A name with ") Z " must not fool the parser: the last ") " ends it.
        ("virt-customize", "42 (a) Z (virt-customize) R 1", True),
        ("bash", "42 (bash) R 1", False),
    ],
)
def test_disk_helpers_are_active_until_they_exit(tmp_path, name, stat, active):
    assert _disk_helper_active(_process(tmp_path, 42, name, stat)) is active


@pytest.mark.parametrize("stat", ["garbage without a name", "42 (qemu-img) "])
def test_an_unparsable_helper_state_counts_as_active(tmp_path, stat):
    assert _disk_helper_active(_process(tmp_path, 42, "qemu-img", stat)) is True


def test_vanished_processes_are_quiet_and_unreadable_ones_may_act(tmp_path):
    vanished = tmp_path / "1" / "comm"
    helper = _process(tmp_path, 2, "qemu-img", None)

    assert _helper_may_act(vanished) is False
    # The comm names a helper, its stat vanished meanwhile: the process exited.
    assert _helper_may_act(helper) is False
    # A stat that cannot be read (here a directory) proves nothing.
    unreadable = _process(tmp_path, 3, "qemu-img", None)
    unreadable.with_name("stat").mkdir()
    assert _helper_may_act(unreadable) is True


def _proc_at(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """Point the module's /proc at *root*."""
    real = Path

    def path(*parts: str) -> Path:
        return root if parts == ("/proc",) else real(*parts)

    monkeypatch.setattr(recovery, "Path", path)


def test_any_live_helper_on_the_host_fails_closed(tmp_path, monkeypatch):
    _proc_at(monkeypatch, tmp_path)
    _process(tmp_path, 10, "bash", "10 (bash) S 1")
    _process(tmp_path, 11, "qemu-img", "11 (qemu-img) Z 1")
    assert disk_helpers_active() is False

    _process(tmp_path, 12, "qemu-img", "12 (qemu-img) S 1")
    assert disk_helpers_active() is True


def test_hosts_without_proc_cannot_prove_quiescence(tmp_path, monkeypatch):
    _proc_at(monkeypatch, tmp_path / "missing")

    assert disk_helpers_active() is True


def test_ownership_conflicts_carry_a_stable_code():
    error = RecoveryConflictError("two owners")

    assert isinstance(error, RuntimeError)
    assert error.code == "publication_ownership_conflict"


def _named_helper(ready: Connection, release: Connection) -> None:
    """Child process: take the name of a qemu-img helper, report, then wait."""
    ctypes.CDLL(None).prctl(15, b"qemu-img", 0, 0, 0)
    ready.send(b"ready")
    release.recv()


@pytest.mark.skipif(not Path("/proc").is_dir(), reason="requires Linux /proc")
def test_exited_unreaped_helper_is_quiescent_but_live_helper_is_not():
    """Exercise Linux's actual zombie state without reaping the helper early.

    A multiprocessing child is reaped only on join (asyncio would reap it at
    once), so its exited state stays observable in /proc.
    """
    context = multiprocessing.get_context("spawn")
    ready_reader, ready_writer = context.Pipe(duplex=False)
    release_reader, release_writer = context.Pipe(duplex=False)
    helper = context.Process(target=_named_helper, args=(ready_writer, release_reader))
    helper.start()
    try:
        assert ready_reader.poll(30)
        assert ready_reader.recv() == b"ready"
        pid = helper.pid
        assert pid is not None
        comm = Path(f"/proc/{pid}/comm")
        assert _disk_helper_active(comm) is True
        release_writer.send(b"x")
        os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)
        assert _disk_helper_active(comm) is False
    finally:
        if helper.is_alive():
            helper.kill()
        helper.join(timeout=5)
