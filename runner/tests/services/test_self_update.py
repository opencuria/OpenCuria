"""The runner fetches the next release and starts its installer, or says why not."""

from __future__ import annotations

import asyncio
import errno
import json
import os
import subprocess
import tarfile
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio
from aiohttp.test_utils import TestServer

from src.config import RunnerSettings
from src.services import releases, self_update, update_state
from src.services.self_update import SelfUpdate
from src.services.update_state import read_update_state
from tests.support.releases import ReleaseHost, pack, tar_file


class Host:
    """An installation, the server of the releases and what systemd was told."""

    def __init__(self, root: Path) -> None:
        self.releases = ReleaseHost()
        self.installation = root / "opencuria"
        self.runner = self.installation / "runners" / "1.43"
        self.state = root / "state"
        self.commands: list[list[str]] = []
        self.runner.mkdir(parents=True)
        (self.runner / "VERSION").write_text("1.43\n")
        (self.runner / ".ready").touch()
        self.releases.write_keys(self.runner / "release-keys")
        self.releases.point("main", "1.44")
        self.releases.publish("1.44")

    def update(self) -> SelfUpdate:
        """Return the self-update of a runner process that starts now."""
        settings = RunnerSettings(state_dir=str(self.state))
        return SelfUpdate(settings, directory=self.runner)

    def downloaded(self) -> list[str]:
        """Return what lies below releases/."""
        directory = self.installation / "releases"
        return sorted(os.listdir(directory)) if directory.is_dir() else []

    def lock(self, pid: int) -> Path:
        """Write the installer's lock file."""
        lock = self.installation / "update" / "lock"
        lock.parent.mkdir(exist_ok=True)
        lock.write_text(f"{pid} runner-update 2026-01-01T00:00:00Z\n")
        return lock


@pytest_asyncio.fixture
async def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Host]:
    host = Host(tmp_path)

    def run(argv: list[str], *, timeout: float) -> None:
        assert timeout > 0
        host.commands.append(argv)

    monkeypatch.setattr(self_update, "run_host_program", run)
    monkeypatch.setattr(self_update, "host_program", lambda name: f"/bin/{name}")
    monkeypatch.setattr(self_update.shutil, "which", lambda _name: "/bin/systemd-run")
    monkeypatch.setattr(releases, "_PAUSE", 0.0)
    async with TestServer(host.releases.application()) as server:
        address = str(server.make_url("")).rstrip("/")
        monkeypatch.setenv("OPENCURIA_RELEASE_POINTERS", address)
        monkeypatch.setenv("OPENCURIA_RELEASE_FILES", address)
        yield host


async def _finish(update: SelfUpdate) -> None:
    assert update._task is not None
    await update._task


async def test_the_installer_of_the_checked_release_is_started(host: Host) -> None:
    update = host.update()

    assert update.is_possible()
    assert update.start("1.44") is None
    # Until systemd has the installer, this process answers for the update.
    assert update.start("1.44") == "An update is already running on the runner's host."
    await _finish(update)

    release = host.installation / "releases" / "1.44"
    assert (release / "install.sh").is_file()
    assert host.downloaded() == ["1.44"]
    [command] = host.commands
    assert command[:2] == ["/bin/systemd-run", "--unit=opencuria-runner-update"]
    assert "--property=Restart=on-abnormal" in command
    assert not any("OPENCURIA_NEXT_HOP" in argument for argument in command)
    assert command[-8:] == [
        "/bin/bash",
        str(release / "install.sh"),
        "runner-update",
        "--yes",
        "--dir",
        str(host.installation),
        "--release",
        str(release),
    ]
    document = json.loads((host.state / "control" / "update.json").read_text())
    at = document.pop("at")
    assert document == {
        "schema": 1,
        "target": "1.44",
        "from": "1.43",
        "state": "preparing",
        "reason": None,
    }
    assert at.endswith("Z")
    assert update.state() == {"state": "preparing", "target": "1.44"}


async def test_a_stop_comes_first_and_the_installer_goes_on(host: Host) -> None:
    host.releases.point("main", "1.46", stops=["1.44"])
    update = host.update()
    assert update.start("1.46") is None
    await _finish(update)
    [command] = host.commands
    assert "--setenv=OPENCURIA_NEXT_HOP=1.46" in command
    assert command[-1].endswith("/releases/1.44")
    assert update.state() == {"state": "preparing", "target": "1.46"}


async def test_files_that_are_there_are_used_again(host: Host) -> None:
    first = host.update()
    assert first.start("1.44") is None
    await _finish(first)
    host.releases.requests.clear()

    again = host.update()
    assert again.start("1.44") is None
    await _finish(again)

    assert host.releases.requests == ["main.json"]
    assert len(host.commands) == 2

    # A damaged one may be in use by the control plane on this host: hands off.
    (host.installation / "releases" / "1.44" / "release.json").write_text("{}")
    assert again.start("1.44") is None
    await _finish(again)
    assert len(host.commands) == 2
    state = again.state()
    assert state is not None
    assert "are damaged" in state.get("reason", "")


async def test_what_a_dead_download_left_is_replaced(host: Host) -> None:
    (host.installation / "releases" / "1.44.partial" / "old").mkdir(parents=True)
    update = host.update()
    assert update.start("1.44") is None
    await _finish(update)
    assert host.downloaded() == ["1.44"]
    assert not (host.installation / "releases" / "1.44" / "old").exists()


@pytest.mark.parametrize(
    ("version", "refusal"),
    [
        ("1.43", "already runs OpenCuria 1.43"),
        ("1.42", "runs OpenCuria 1.43, which is newer"),
        ("1.43-dev.9", "which is newer"),
        ("latest", "not the version of a release"),
        ("1.44/../../evil", "not the version of a release"),
        ("0.0-local", "not the version of a release"),
    ],
)
async def test_the_backend_can_only_name_a_newer_release(
    host: Host, version: str, refusal: str
) -> None:
    update = host.update()
    assert refusal in str(update.start(version))
    assert (update._task, update.state(), host.releases.requests) == (None, None, [])


async def _failure(host: Host, version: str = "1.44") -> str:
    """Run an update that fails before the installer; return the reason."""
    update = host.update()
    assert update.start(version) is None
    await _finish(update)
    state = update.state()
    assert state is not None
    assert (state["state"], state["target"]) == ("failed", version)
    assert host.commands == []
    assert not any(name.endswith(".partial") for name in host.downloaded())
    reason = state.get("reason", "")
    assert str(host.installation.parent) not in reason
    return reason


async def test_a_wrong_signature_is_refused(host: Host) -> None:
    host.releases.key = ReleaseHost().key
    host.releases.sign("1.44")
    assert await _failure(host) == "The signature of OpenCuria 1.44 is not valid"


async def test_a_changed_archive_is_refused(host: Host) -> None:
    name = "v1.44/opencuria-1.44.tar.gz"
    archive = host.releases.files[name]
    host.releases.files[name] = archive[:-1] + bytes([archive[-1] ^ 1])
    assert "does not match the signed release" in await _failure(host)


async def test_a_signed_archive_that_leads_outside_is_refused(host: Host) -> None:
    link = tar_file("opencuria-1.44/x", type=tarfile.SYMTYPE, linkname="/")
    host.releases.publish("1.44", pack((link, b"")))
    assert "is not a valid release archive" in await _failure(host)


async def test_a_withdrawn_version_is_refused(host: Host) -> None:
    host.releases.point("main", "1.45", withdrawn=["1.44"])
    assert await _failure(host) == "OpenCuria 1.44 was withdrawn"


async def test_a_major_version_without_a_stop_is_refused(host: Host) -> None:
    assert "skips a major version" in await _failure(host, "3.0")


async def test_a_full_disk_is_not_filled_further(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        self_update.shutil, "disk_usage", lambda _path: SimpleNamespace(free=2**29)
    )
    assert "less than 1 GB free" in await _failure(host)
    assert "v1.44/release.json" not in host.releases.requests


async def test_a_disk_that_fills_up_meanwhile_leaves_nothing(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_release: object, directory: Path) -> None:
        directory.mkdir(parents=True)
        raise OSError(28, "No space left on device", str(directory))

    monkeypatch.setattr(self_update, "unpack_release", fail)
    assert await _failure(host) == "The runner's host failed: No space left on device"


async def test_a_mistake_is_logged_and_told_without_details(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_release: object, _directory: Path) -> None:
        raise RuntimeError("a secret detail")

    monkeypatch.setattr(self_update, "unpack_release", fail)
    assert "in the log of the runner" in await _failure(host)


async def test_systemd_that_refuses_the_installer(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(argv: list[str], *, timeout: float) -> None:
        raise subprocess.CalledProcessError(1, argv, stderr="Unit already exists")

    monkeypatch.setattr(self_update, "run_host_program", refuse)
    assert "systemd on the runner's host did not start" in await _failure(host)


async def test_a_runner_that_stops_meanwhile_says_so(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()

    async def wait(_self: SelfUpdate, _target: object) -> None:
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(SelfUpdate, "_fetch", wait)
    update = host.update()
    assert update.start("1.44") is None
    await started.wait()
    assert update._task is not None
    update._task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await update._task
    assert read_update_state(host.state) == {
        "state": "failed",
        "target": "1.44",
        "reason": "The runner was stopped before the update began",
    }


@pytest.mark.parametrize("missing", ["VERSION", ".ready", "release-keys/", "systemd"])
async def test_only_an_installed_release_updates_itself(
    host: Host, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    if missing == "systemd":
        monkeypatch.setattr(self_update.shutil, "which", lambda _name: None)
    elif missing == "release-keys/":
        for key in (host.runner / "release-keys").iterdir():
            key.unlink()
    else:
        (host.runner / missing).unlink()
    update = host.update()
    assert not update.is_possible()
    assert "Update it on its host" in str(update.start("1.44"))


def test_the_runner_of_a_source_tree_does_not_update_itself(tmp_path: Path) -> None:
    assert not SelfUpdate(RunnerSettings(state_dir=str(tmp_path))).is_possible()


# -- an update that somebody else works on, or nobody --------------------------------


def _write(host: Host, state: str, target: str = "1.44") -> None:
    path = host.state / "control" / "update.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": 1, "state": state, "target": target}))


@pytest.mark.parametrize("state", ["waiting", "preparing", "switching"])
async def test_an_update_nobody_works_on_ends(
    host: Host, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    now = 1000.0
    monkeypatch.setattr(self_update.time, "monotonic", lambda: now)
    _write(host, state)
    host.lock(2**22 + 1)  # above every PID
    update = host.update()

    assert update.state() == {"state": state, "target": "1.44"}
    now += 119
    assert update.state() == {"state": state, "target": "1.44"}
    now += 1
    abandoned = update.state()
    assert abandoned is not None
    assert (abandoned["state"], abandoned["target"]) == ("failed", "1.44")
    assert "cut off" in abandoned.get("reason", "")
    # Also for the runner after the next restart, which does not wait again.
    assert host.update().state() == abandoned

    # The version that the update wanted runs: only its installer did not say so.
    _write(host, state, "1.43")
    assert update.state() == {"state": state, "target": "1.43"}
    now += 120
    assert update.state() == {"state": "done", "target": "1.43"}
    assert host.update().state() == {"state": "done", "target": "1.43"}


async def test_the_end_is_told_although_the_disk_is_full(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1000.0
    monkeypatch.setattr(self_update.time, "monotonic", lambda: now)
    _write(host, "switching")
    update = host.update()
    update.state()
    now += 120

    def full(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(update_state, "write_private_file", full)
    ended = update.state()
    assert ended is not None
    assert ended["state"] == "failed"
    assert update.state() == ended


async def test_a_living_installer_takes_the_time_it_needs(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1000.0
    monkeypatch.setattr(self_update.time, "monotonic", lambda: now)
    _write(host, "waiting")
    update = host.update()
    take_lock = 'exec 9>>"$0"; echo "$$ update" >"$0"; echo; read -r _'
    installer = await asyncio.create_subprocess_exec(
        "/bin/bash",
        "-c",
        take_lock,
        str(host.lock(0)),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        assert installer.stdout is not None
        await installer.stdout.readline()
        assert update.start("1.44") == (
            "An update is already running on the runner's host."
        )
        assert update.state() == {"state": "waiting", "target": "1.44"}
        now += 3600
        assert update.state() == {"state": "waiting", "target": "1.44"}
    finally:
        await installer.communicate()
    # It is dead: from here on systemd has two minutes to start another one.
    assert update.state() == {"state": "waiting", "target": "1.44"}


async def test_an_outcome_stays(host: Host) -> None:
    _write(host, "done")
    assert host.update().state() == {"state": "done", "target": "1.44"}


async def test_a_second_try_is_told_from_its_first_moment(host: Host) -> None:
    host.releases.key = ReleaseHost().key
    host.releases.sign("1.44")
    assert "signature" in await _failure(host)
    update = host.update()

    assert update.start("1.44") is None
    # Its task did not run yet: the reason of the first try is history all the same.
    assert update.state() == {"state": "preparing", "target": "1.44"}
    await _finish(update)
    assert (update.state() or {}).get("state") == "failed"


async def test_a_failure_is_told_although_nothing_can_be_written(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    _write(host, "done")
    monkeypatch.setattr(update_state, "write_private_file", full)
    monkeypatch.setattr(
        self_update.shutil, "disk_usage", lambda _path: SimpleNamespace(free=0)
    )
    assert "less than 1 GB free" in await _failure(host)
