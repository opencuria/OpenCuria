"""The runner's part of its own update, started by the backend.

The backend can only name a version: where releases come from is a setting of
this host, and what counts as one is decided by the keys of the version that
runs now. This process downloads and checks the release and then starts its
installer in a systemd unit of its own, the same one an administrator would run
(installer/runner-switch.sh). That one waits for image builds, replaces the
runner, waits until it is connected and takes everything back if it is not.

Whoever works on the update notes its state (``update_state``). If the installer
dies, systemd starts it again and it cleans up. If nobody does that either, the
runner that runs notes how the update ended, so that it never stays halfway.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import time
from pathlib import Path
from typing import Literal

import structlog

from src.config import RunnerSettings
from src.generated import realtime_runner as protocol
from src.runtime.qemu.host_commands import host_program, run_host_program
from src.versions import Version, runner_version

from .releases import (
    ReleaseError,
    ReleaseServer,
    holds_release,
    load_release_keys,
    next_version,
    released_version,
    unpack_release,
)
from .update_state import read_update_state, write_update_state

logger = structlog.get_logger(__name__)

#: ``<installation>/runners/<version>``, once the installer put this runner there.
_RUNNER_DIR = Path(__file__).resolve().parents[2]
_UNIT = "opencuria-runner-update"
#: Bytes that stay free beside the release: workspaces live on the same disk.
_FREE_SPACE = 1024 * 1024 * 1024
#: Seconds an update may be without anybody who works on it. systemd starts a dead
#: installer again long before.
_UNATTENDED = 120.0


class SelfUpdate:
    """Starts the update of the runner in *directory* and tells how it goes on."""

    def __init__(
        self, settings: RunnerSettings, *, directory: Path = _RUNNER_DIR
    ) -> None:
        self._settings = settings
        self._directory = directory
        self._installation = directory.parent.parent
        self._version = runner_version(directory / "VERSION")
        self._task: asyncio.Task[None] | None = None
        self._unattended_since: float | None = None
        #: A state of the update this process prepares, until its file holds it.
        self._unwritten: protocol.RunnerUpdateState | None = None

    def is_possible(self) -> bool:
        """Whether this is an installed release on a host with systemd."""
        return (
            not self._version.is_development
            and self._directory.parent.name == "runners"
            and (self._directory / ".ready").is_file()
            and any((self._directory / "release-keys").glob("*.pem"))
            and shutil.which("systemd-run") is not None
        )

    def start(self, version: str) -> str | None:
        """Begin the update to *version*; return why not, if it cannot begin.

        From then on :meth:`state` tells of this update, not of the last one.
        """
        try:
            target = released_version(version)
        except ValueError:
            return "This is not the version of a release."
        if not self.is_possible():
            return "This runner cannot update itself. Update it on its host."
        if target == self._version:
            return f"The runner already runs OpenCuria {target}."
        if target < self._version:
            return f"The runner runs OpenCuria {self._version}, which is newer."
        if self._is_attended():
            return "An update is already running on the runner's host."
        self._unwritten = {"state": "preparing", "target": str(target)}
        self._task = asyncio.create_task(self._prepare(target))
        return None

    def state(self) -> protocol.RunnerUpdateState | None:
        """Return the progress or outcome of the last update; None without one."""
        if (unwritten := self._unwritten) is not None:
            return unwritten
        update = read_update_state(self._settings.state_dir)
        if (
            update is None
            or update["state"] in ("done", "failed")
            or self._is_attended()
        ):
            self._unattended_since = None
            return update
        now = time.monotonic()
        if self._unattended_since is None:
            self._unattended_since = now
        if now - self._unattended_since < _UNATTENDED:
            return update
        return self._end_unattended(update["target"])

    def _end_unattended(self, target: str) -> protocol.RunnerUpdateState:
        """Note and return the outcome of an update that nobody works on any more."""
        end: protocol.RunnerUpdateState = {"state": "done", "target": target}
        if target != str(self._version):
            end["state"] = "failed"
            end["reason"] = (
                "The update was cut off on the runner's host. Start it again."
            )
        logger.warning("update_unattended", version=target, state=end["state"])
        try:
            write_update_state(self._settings.state_dir, end)
            self._unattended_since = None
        except (OSError, ValueError) as exc:
            logger.warning("update_state_not_written", error=str(exc))
        return end

    def _is_attended(self) -> bool:
        """Whether this process or an installer works on this installation now."""
        if self._task is not None and not self._task.done():
            return True
        # The installer keeps the lock open as descriptor 9 and writes its PID into it.
        lock = self._installation / "update" / "lock"
        try:
            pid = int(lock.read_text(encoding="utf-8").split(maxsplit=1)[0])
            return Path(f"/proc/{pid}/fd/9").samefile(lock)
        except (OSError, ValueError, IndexError):
            return False

    async def _prepare(self, target: Version) -> None:
        """Fetch the next release on the way to *target* and start its installer."""
        try:
            await asyncio.to_thread(self._note, "preparing", target)
            step, directory = await self._fetch(target)
            await asyncio.to_thread(self._launch, directory, target)
            self._unwritten = None  # The installer writes from now on.
        except ReleaseError as exc:
            reason = str(exc)
        except asyncio.CancelledError:
            self._note(
                "failed", target, "The runner was stopped before the update began"
            )
            raise
        except OSError as exc:
            logger.exception("self_update_failed", version=str(target))
            reason = f"The runner's host failed: {exc.strerror or type(exc).__name__}"
        except Exception:
            logger.exception("self_update_failed", version=str(target))
            reason = "An unexpected error; its cause is in the log of the runner"
        else:
            logger.info("self_update_started", version=str(target), step=str(step))
            return
        logger.warning("self_update_refused", version=str(target), reason=reason)
        await asyncio.to_thread(self._note, "failed", target, reason)

    def _note(
        self,
        state: Literal["preparing", "failed"],
        target: Version,
        reason: str | None = None,
    ) -> None:
        """Write a state; without room for it this process remembers it."""
        update: protocol.RunnerUpdateState = {"state": state, "target": str(target)}
        if reason is not None:
            update["reason"] = reason
        self._unwritten = update
        try:
            write_update_state(
                self._settings.state_dir, update, installed=str(self._version)
            )
            self._unwritten = None
        except OSError as exc:
            logger.warning("update_state_not_written", error=str(exc))

    async def _fetch(self, target: Version) -> tuple[Version, Path]:
        """Return the next version on the way to *target* and its checked files."""
        server = ReleaseServer(
            pointers=self._settings.release_pointers, files=self._settings.release_files
        )
        keys = load_release_keys(self._directory / "release-keys")
        step = next_version(self._version, target, await server.pointer(target))
        directory = self._installation / "releases" / str(step)
        if await asyncio.to_thread(directory.exists):
            # The control plane on this host has it already, or an earlier try.
            if await asyncio.to_thread(holds_release, directory, step, keys):
                return step, directory
            raise ReleaseError(
                f"The files of OpenCuria {step} on the runner's host are damaged."
                " Run its installer there"
            )
        partial = directory.with_name(f"{step}.partial")
        await asyncio.to_thread(self._make_room, partial)
        release = await server.download(step, keys)
        try:
            await asyncio.to_thread(unpack_release, release, partial)
            await asyncio.to_thread(partial.rename, directory)
        finally:
            await asyncio.to_thread(shutil.rmtree, partial, ignore_errors=True)
        return step, directory

    def _make_room(self, partial: Path) -> None:
        """Remove what an earlier download left; refuse to fill the disk."""
        shutil.rmtree(partial, ignore_errors=True)
        if shutil.disk_usage(self._installation).free < _FREE_SPACE:
            raise ReleaseError("The disk of the runner's host has less than 1 GB free")

    def _launch(self, release: Path, target: Version) -> None:
        """Start the installer of *release*, which outlives this process (blocking).

        An installer that is killed starts again and first cleans up; one that
        ends by itself, whatever its result, has noted that and does not.
        """
        command = [
            host_program("systemd-run"),
            f"--unit={_UNIT}",
            "--description=OpenCuria: update of the runner",
            "--collect",
            "--quiet",
            "--property=Type=exec",
            "--property=Restart=on-abnormal",
            "--property=RestartSec=5",
            "--property=StartLimitIntervalSec=86400",
            "--property=StartLimitBurst=3",
            # A step that needs too much memory fails; the installer takes it back.
            "--property=OOMPolicy=continue",
            # A stop on the way: its installer goes on to the target afterwards.
            *(
                [f"--setenv=OPENCURIA_NEXT_HOP={target}"]
                if release.name != str(target)
                else []
            ),
            "/bin/bash",
            str(release / "install.sh"),
            "runner-update",
            "--yes",
            "--dir",
            str(self._installation),
            "--release",
            str(release),
        ]
        try:
            run_host_program(command, timeout=60)
        except (subprocess.SubprocessError, OSError) as exc:
            output = (
                exc.stderr if isinstance(exc, subprocess.CalledProcessError) else ""
            )
            logger.exception("self_update_not_started", output=str(output)[:500])
            raise ReleaseError(
                "systemd on the runner's host did not start the installer"
            ) from exc
