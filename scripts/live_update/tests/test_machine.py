"""Tests for what the test may do to a machine, and what it sees of it."""

import os
import threading
from dataclasses import replace

import pytest

from live_update import machine
from live_update.machine import Gauge, Guest, State, memory_in_use, refusal, require
from release.tools import ReleaseError
from release.versions import required


@pytest.fixture
def bare(tmp_path, monkeypatch):
    """Return the root of a machine the test may use."""
    (tmp_path / "dev").mkdir()
    (tmp_path / "dev" / "kvm").touch()
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(machine.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(machine, "ask", lambda *_, **__: "v2.0")
    return tmp_path


def test_a_throwaway_machine_without_an_installation_is_fine(bare):
    assert refusal(declared=True, root=bare) == ""


@pytest.mark.parametrize(
    "trace",
    [
        "opt/opencuria",
        "var/lib/opencuria",
        "var/lib/opencuria-runner",
        "etc/systemd/system/opencuria-runner.service",
        "run/opencuria",
    ],
)
def test_any_trace_of_an_installation_refuses_whatever_was_declared(bare, trace):
    (bare / trace).mkdir(parents=True)

    assert f"/{trace}" in refusal(declared=True, root=bare)


def test_a_machine_nobody_gave_up_is_refused(bare):
    assert "--throwaway" in refusal(declared=False, root=bare)


def test_what_is_missing_is_named(bare, monkeypatch):
    monkeypatch.setattr(machine.shutil, "which", lambda name: name != "openssl" or None)
    assert refusal(declared=True, root=bare) == "Missing programs: openssl"
    monkeypatch.setattr(machine, "ask", lambda argv, **_: argv[1] != "buildx" and "v2")
    seen = refusal(declared=True, root=bare)
    assert seen == "Missing programs: openssl, docker buildx"
    (bare / "dev" / "kvm").unlink()
    assert "/dev/kvm" in refusal(declared=True, root=bare)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    assert "root" in refusal(declared=True, root=bare)


def test_a_reason_ends_the_program():
    require("")
    with pytest.raises(ReleaseError, match="no kvm"):
        require("no kvm")


def test_the_state_holds_what_belongs_to_the_installation(tmp_path, monkeypatch):
    for name in ("update/log", "backups/1.0", "releases/1.0/deeper"):
        (tmp_path / name).mkdir(parents=True)
    answers = {
        "ps": "db running\nbackend exited 1.0\n running",
        "exec": "17",
        "list-units": "opencuria-runner.service loaded active running A\nssh.service x\n",
    }
    monkeypatch.setattr(machine, "ask", lambda argv, **_: answers[argv[1]])

    state = State.read(tmp_path)

    assert state.containers == ("backend exited 1.0", "db running", "running")
    assert state.units == ("opencuria-runner.service",)
    assert state.files == ("releases", "releases/1.0")
    assert state.memory > 0
    assert state.disk > 0
    assert state.connections == 17


def test_an_update_leaves_nothing_but_the_new_version():
    before = State(
        ("backend exited 0.9", "backend running 1.0", "db running"),
        ("opencuria-runner.service",),
        ("releases/0.9", "releases/1.0", "runner", "runners/1.0"),
        memory=1000,
        disk=5000,
        connections=14,
    )
    after = replace(
        before,
        containers=("backend exited 1.0", "backend running 1.1", "db running"),
        files=("releases/1.0", "releases/1.1", "runner", "runners/1.1"),
        memory=1100,
        connections=34,
    )
    old, new = required("1.0"), required("1.1")
    assert before.left_behind(after, old, new) == []

    worse = replace(
        after,
        containers=("backend running 1.0", "backend running 1.1"),
        files=(*after.files, "releases/0.9"),
        memory=2000,
        disk=9000,
        connections=35,
    )
    assert before.left_behind(worse, old, new) == [
        "containers: backend running 1.0 is left over",
        "containers: backend exited 1.0 is gone",
        "containers: db running is gone",
        "files: releases/0.9 is left over",
        "memory: 1000 MB more than before",
        "disk: 4000 MB more than before",
        "database: 21 connections more than before",
    ]


def test_the_gauge_remembers_the_peak(monkeypatch):
    seen = iter([100, 300, 200])
    ended = threading.Event()

    def look():
        try:
            return next(seen)
        except StopIteration:
            ended.set()
            return 0

    monkeypatch.setattr(machine, "memory_in_use", look)

    with Gauge() as gauge:
        ended.wait(10)

    assert gauge.peak == 300


def test_memory_is_what_programs_hold_besides_the_guests(tmp_path):
    files = {
        "meminfo": "MemTotal: 5120000 kB\nMemAvailable: 1024000 kB\nHugePages_Total: 0\n",
        "7/comm": "python\n",
        "7/status": "Name:\tpython\nVmRSS:\t 512000 kB\nThreads:\t1\n",
        "8/comm": "qemu-system-x86\n",
        "8/status": "Name:\tqemu-system-x86\nVmRSS:\t 2048000 kB\n",
        "9/comm": "qemu-system-x86\n",
        "9/status": "Name:\tqemu-system-x86\nState:\tZ (zombie)\n",
        "10/status": "Name:\tended while it was listed\n",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text)

    assert memory_in_use(tmp_path) == 2000
    assert 10 < memory_in_use() < 10_000_000


def test_the_guest_is_asked_at_its_address(monkeypatch):
    asked = []

    def ask(argv, **_):
        asked.append(argv)
        if argv[0] == "virsh":
            return " vnet0 52:54:00:00:00:01 ipv4 10.100.0.2/30"
        return "1957 410"

    monkeypatch.setattr(machine, "ask", ask)

    assert Guest("w").memory() == {"total": 1957, "used": 410}
    assert asked[0][-1] == "opencuria-workspace-w"
    assert asked[1][0] == "ssh"
    assert asked[1][-2:] == ["root@10.100.0.2", "free -m | awk '/^Mem/ {print $2, $3}'"]


def test_what_the_worker_before_started_in_the_guest_is_counted(monkeypatch):
    guest = Guest("w")
    monkeypatch.setattr(guest, "run", lambda _: "10\n700\n701\n")

    assert guest.brokers(700.5) == 1
    assert guest.brokers(60) == 2
