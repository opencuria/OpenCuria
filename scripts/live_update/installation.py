"""The installation under test, handled the way an admin does: installer and commands."""

from __future__ import annotations

import json
import os
import signal
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from live_update.api import Json
from live_update.machine import SERVER, SERVER_HOST, SERVER_NETWORK, query
from live_update.releases import REGISTRY
from live_update.tools import CheckError, ask, start, tail, wait_for
from release.versions import Version

DIRECTORY = Path("/opt/opencuria")
RUNNER = "opencuria-runner.service"
GUARD = "opencuria-update-resume.service"
ADMIN = "admin@example.com"

#: The steps of an update with control plane and runner, as its journal names them.
STEPS = (
    *("prepare", "backup", "migrate", "start", "worker", "switch"),
    *("retire", "infra", "runner", "cleanup"),
)
#: Seconds an installation or an update may take, and those after which a worker that
#: was replaced hands its runs over instead of finishing them.
LIMIT = 900
HANDOVER = 20
#: Seconds in which a worker without a command that still runs is gone.
_RETIRED = 120

#: Where releases come from; a host with mirrors sets the same.
MIRRORS = {
    "OPENCURIA_RELEASE_POINTERS": f"http://{SERVER}/releases/pointers",
    "OPENCURIA_RELEASE_FILES": f"http://{SERVER}/releases/files",
    "OPENCURIA_RELEASE_SOURCES": f"http://{SERVER}/releases/sources",
    "OPENCURIA_SOURCE_IMAGES": f"{REGISTRY}/opencuria",
}
#: The settings of the control plane and of the runner that this test needs.
SERVER_SETTINGS = {
    **MIRRORS,
    "PROVIDER_PRIVATE_HOSTS": SERVER_HOST,
    "EXECUTION_HANDOVER_AFTER_SECONDS": str(HANDOVER),
}
RUNNER_SETTINGS = {
    "RUNNER_WORKSPACE_ALLOWED_CIDRS": SERVER_NETWORK,
    "RUNNER_QEMU_BUILD_VCPUS": "2",
    # A virtual machine in a virtual machine takes its time.
    "RUNNER_QEMU_SSH_TIMEOUT": "300",
    "RUNNER_QEMU_CLOUD_INIT_TIMEOUT": "900",
}


@dataclass
class Run:
    """An installer that runs."""

    process: subprocess.Popen[bytes]
    log: Path

    def end(self, seconds: float = LIMIT) -> int:
        """Return its exit status."""
        try:
            return self.process.wait(seconds)
        except subprocess.TimeoutExpired:
            self.kill()
            raise CheckError(
                f"The installer did not end in {seconds:.0f} s; {tail(self.log)}"
            ) from None

    def expect(self, status: int) -> None:
        """Wait for the end and look at the exit status."""
        seen = self.end()
        if seen != status:
            raise CheckError(
                f"Expected: the installer ends with {status}\nSeen: {seen}, "
                f"{tail(self.log)}"
            )

    def kill(self) -> None:
        """End it and everything it started at once, as a crash does."""
        os.killpg(self.process.pid, signal.SIGKILL)
        self.process.wait()


class Installation:
    """OpenCuria on this machine."""

    def __init__(self, logs: Path, password: str) -> None:
        self._logs, self._password = logs, password
        self._runs = 0

    def _start(self, name: str, argv: list[str], more: Mapping[str, str]) -> Run:
        self._runs += 1
        log = self._logs / f"installer-{self._runs:02d}-{name}.log"
        return Run(start(argv, log, {**os.environ, **more}), log)

    def install(self, script: Path) -> Run:
        """Start the first installation: control plane and runner on this machine."""
        argv = [
            "bash",
            str(script),
            "full",
            "--insecure-http",
            "--yes",
            "--no-previews",
        ]
        argv += ["--admin-email", ADMIN, "--admin-password", self._password]
        return self._start("install", argv, MIRRORS)

    def update(self, name: str = "update") -> Run:
        """Start what an admin types to update."""
        return self._start(name, ["opencuria", "update", "--yes"], {})

    def configure(self) -> None:
        """Set what this test needs; the next update to the same version applies it."""
        for path, settings in (
            (DIRECTORY / ".env", SERVER_SETTINGS),
            (DIRECTORY / "runner" / ".env", RUNNER_SETTINGS),
        ):
            lines = path.read_text(encoding="utf-8").splitlines()
            kept = [line for line in lines if line.partition("=")[0] not in settings]
            added = [f"{name}={value}" for name, value in settings.items()]
            path.write_text("\n".join([*kept, *added]) + "\n", encoding="utf-8")

    # -- what it says of itself ----------------------------------------------------

    def journal(self) -> dict[str, str]:
        """Return the record of the update that runs, nothing without one."""
        return self._document("journal.json")

    def result(self) -> dict[str, str]:
        """Return how the last update ended."""
        return self._document("last.json")

    def _document(self, name: str) -> dict[str, str]:
        try:
            text = (DIRECTORY / "update" / name).read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        return cast("dict[str, str]", json.loads(text))

    def reached(self, step: str, run: Run) -> None:
        """Wait until an update is at *step*, past it, or over."""
        goal = STEPS.index(step)

        def look() -> bool:
            now = self.journal().get("step") or STEPS[0]
            return STEPS.index(now) >= goal or run.process.poll() is not None

        wait_for(f"the step {step}", look, LIMIT, seen=self.journal, every=0.1)

    def workers(self) -> list[Json]:
        """Return every worker that lives, as the API's container knows them."""
        backend = self.container("backend")
        argv = ["docker", "exec", backend, "python", "manage.py", "execution_status"]
        status = cast("dict[str, list[Json]]", json.loads(ask(argv)))
        return [worker for worker in status["workers"] if worker["alive"]]

    def alone(self) -> Json:
        """Wait until the worker of the release that serves is the only one."""
        version = self.versions()["execution"]

        def look() -> Json | None:
            workers = self.workers()
            alone = [worker["version"] for worker in workers] == [version]
            return workers[0] if alone else None

        return wait_for(
            f"only the worker of {version}", look, _RETIRED, seen=self.workers
        )

    def moved(self) -> set[str]:
        """Return the engines of which a worker gave a run to the next one."""
        engines = "SELECT DISTINCT harness_id FROM harness_run WHERE handover_count > 0"
        return set(query(engines).split())

    def container(self, service: str) -> str:
        """Return the container of a service of the release that serves."""
        active = cast(
            "Json", json.loads((DIRECTORY / "active.json").read_text("utf-8"))
        )
        found = self.containers(service, str(active["release"]))
        if len(found) != 1:
            raise CheckError(f"Expected: one container of {service}\nSeen: {found}")
        return found[0]

    def containers(self, service: str, release: str = "") -> list[str]:
        """Return the running containers of a service, by default of every release."""
        filters = [f"label=com.docker.compose.service={service}"]
        filters += [f"label=opencuria.release={release}"] if release else []
        flags = [part for name in filters for part in ("--filter", name)]
        shown = ["docker", "ps", *flags, "--format", "{{.Names}}"]
        return ask(shown).splitlines()

    def versions(self) -> dict[str, str]:
        """Return the version each part of the installation runs."""
        shown = '{{index .Config.Labels "opencuria.version"}}'
        services = ("backend", "webapp", "execution", "recovery")
        found = {
            service: ask(
                ["docker", "inspect", "--format", shown, self.container(service)]
            )
            for service in services
        }
        runner = DIRECTORY / "runner" / "VERSION"
        return {**found, "runner": runner.read_text(encoding="utf-8").strip()}


def everywhere(version: Version) -> dict[str, str]:
    """Return what ``versions`` says when every part runs *version*."""
    parts = ("backend", "webapp", "execution", "recovery", "runner")
    return dict.fromkeys(parts, str(version))
