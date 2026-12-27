"""The machine the test runs on.

Whether it may run there, what lies around on it, and a place beside it for what the
installation has to reach.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import sys
import threading
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from live_update.api import Json
from live_update.tools import ask, start, wait_for
from release.tools import ReleaseError
from release.versions import Version

#: What an installation has, or leaves on a machine; one of them is enough to refuse.
_TRACES = (
    "opt/opencuria",
    "var/lib/opencuria",
    "var/lib/opencuria-runner",
    "etc/systemd/system/opencuria-runner.service",
    "etc/systemd/system/opencuria-update-resume.service",
    "run/opencuria",
)
_PROGRAMS = ("docker", "git", "openssl", "ip", "curl", "systemctl")
_PLUGINS = ("buildx", "compose")
_NAMESPACE = "live-update"
_HERE, _THERE = "10.213.0.1", "10.213.0.2"
_PORT = 8080

#: In these an installation keeps something of every update, from the first one on.
_GROWS = {"backups", "update"}
#: What something of a release ends with.
_RELEASE = re.compile(r"\d\.\d+$")
#: Megabytes an update may add: caches of new processes; a backup and a few layers.
_MORE_MEMORY, _MORE_DISK = 400, 500
#: The connections each program keeps for its next questions; a run gives its own back.
_MORE_CONNECTIONS = 20
#: What asks the database.
_ASK = ("docker", "exec", "opencuria_db", "psql", "--username", "opencuria")
#: The programs come through the network, whoever asks here does not.
_CONNECTED = "SELECT count(*) FROM pg_stat_activity WHERE client_addr IS NOT NULL"

#: What agents, installer and API reach the stand-in model and the releases at.
SERVER = f"{_THERE}:{_PORT}"
#: The only address of this machine's networks that guests may reach.
SERVER_NETWORK = f"{_THERE}/32"
SERVER_HOST = _THERE


def refusal(*, declared: bool, root: Path = Path("/")) -> str:
    """Return why the test must not run here, nothing if it may.

    It installs, breaks and kills an OpenCuria: only on a machine that has none and
    that somebody declared as throwaway.
    """
    if traces := [name for name in _TRACES if (root / name).exists()]:
        return f"This machine has an OpenCuria installation: /{', /'.join(traces)}"
    if not declared:
        return "Pass --throwaway on a machine that nobody needs any more"
    if os.geteuid() != 0:
        return "The installer needs root"
    if not (root / "dev/kvm").exists():
        return "Workspaces are virtual machines: /dev/kvm is missing"
    missing = [name for name in _PROGRAMS if shutil.which(name) is None]
    if "docker" not in missing:
        plugins = [["docker", name, "version"] for name in _PLUGINS]
        missing += [" ".join(one[:2]) for one in plugins if not ask(one, fails=True)]
    if missing:
        return f"Missing programs: {', '.join(missing)}"
    return ""


class Server:
    """The stand-in model and the files of the releases, on a neighbour of this machine.

    Guests reach no address of their host. So the server has a network of its own, which
    they are allowed to reach by the setting an admin has for that.
    """

    def __init__(self, directory: Path, served: Path) -> None:
        self.journal = directory / "model.jsonl"
        self._log, self._served = directory / "model.log", served
        self._process: subprocess.Popen[bytes] | None = None

    def open(self) -> None:
        """Create the network and start the server in it."""
        inside = ["ip", "-n", _NAMESPACE]
        for argv in (
            ["ip", "netns", "add", _NAMESPACE],
            [
                *("ip", "link", "add", _NAMESPACE, "type", "veth"),
                *("peer", "name", "eth0", "netns", _NAMESPACE),
            ],
            ["ip", "address", "add", f"{_HERE}/30", "dev", _NAMESPACE],
            ["ip", "link", "set", _NAMESPACE, "up"],
            [*inside, "address", "add", f"{_THERE}/30", "dev", "eth0"],
            [*inside, "link", "set", "eth0", "up"],
            [*inside, "link", "set", "lo", "up"],
            [*inside, "route", "add", "default", "via", _HERE],
        ):
            ask(argv)
        self.journal.touch()
        serve = [sys.executable, "-m", "live_update.model.server", _THERE, str(_PORT)]
        serve += [str(self._served), str(self.journal)]
        self._process = start(["ip", "netns", "exec", _NAMESPACE, *serve], self._log)
        probe = ["curl", "-fsS", f"http://{SERVER}/v1/models"]
        wait_for("the stand-in model", lambda: ask(probe, fails=True), 30)

    def close(self) -> None:
        """Stop the server and remove its network."""
        if self._process is not None:
            self._process.kill()
            self._process.wait()
        ask(["ip", "netns", "delete", _NAMESPACE], fails=True)


def query(sql: str) -> str:
    """Return what the database of the installation answers, a line for each row."""
    return ask([*_ASK, "--tuples-only", "--no-align", "--command", sql])


@dataclass(frozen=True)
class State:
    """What there is of OpenCuria on this machine at one moment."""

    #: The containers by service and version, running or not.
    containers: tuple[str, ...]
    units: tuple[str, ...]
    #: The files of the installation; those of the runner are in a version of their own.
    files: tuple[str, ...]
    #: Megabytes that are in use, see :func:`memory_in_use`.
    memory: int
    disk: int
    #: Those of the programs to the database.
    connections: int

    @classmethod
    def read(cls, installation: Path) -> State:
        """Look at the machine."""
        shown = ('{{.Label "com.docker.compose.service"}}', "{{.State}}")
        shown += ('{{.Label "opencuria.version"}}',)
        containers = ask(["docker", "ps", "--all", "--format", " ".join(shown)])
        units = ask(["systemctl", "list-units", "--all", "--plain", "--no-legend"])
        names = [line.split()[0] for line in units.splitlines() if line.strip()]
        return cls(
            tuple(sorted(line.strip() for line in containers.splitlines())),
            tuple(sorted(name for name in names if "opencuria" in name)),
            _layout(installation),
            memory_in_use(),
            shutil.disk_usage("/").used >> 20,
            int(query(_CONNECTED)),
        )

    def left_behind(self, later: State, old: Version, new: Version) -> list[str]:
        """Return what an update from *old* to *new* left over, or took away."""
        found: list[str] = []
        for kind in ("containers", "units", "files"):
            names = cast("tuple[str, ...]", getattr(self, kind))
            wanted = Counter(_updated(names, str(old), str(new)))
            has = Counter(cast("tuple[str, ...]", getattr(later, kind)))
            found += [f"{kind}: {name} is left over" for name in has - wanted]
            found += [f"{kind}: {name} is gone" for name in wanted - has]
        for what, more, allowed in (
            ("memory", later.memory - self.memory, _MORE_MEMORY),
            ("disk", later.disk - self.disk, _MORE_DISK),
        ):
            if more > allowed:
                found.append(f"{what}: {more} MB more than before")
        if (more := later.connections - self.connections) > _MORE_CONNECTIONS:
            found.append(f"database: {more} connections more than before")
        return found


def _updated(names: Iterable[str], old: str, new: str) -> Iterator[str]:
    """Yield what there has to be of *names* after an update from *old* to *new*.

    The release before stays, switched off, for the way back; the one before it goes.
    """
    for name in names:
        rest = name.removesuffix(old)
        if rest != name:
            yield rest + new
            if rest.endswith((" running ", "releases/")):
                yield name.replace("running", "exited")
        elif not _RELEASE.search(name):
            yield name


def memory_in_use(proc: Path = Path("/proc")) -> int:
    """Return the megabytes of memory that programs hold, virtual machines left out.

    A guest takes more and more of what it was given: that is the user's work.
    """
    whole = _sizes(proc / "meminfo")
    guests = 0
    for status in proc.glob("[0-9]*/status"):
        # It may have ended since it was listed.
        with contextlib.suppress(FileNotFoundError, ProcessLookupError):
            if status.with_name("comm").read_text("utf-8").startswith("qemu-system"):
                guests += _sizes(status).get("VmRSS", 0)
    return (whole["MemTotal"] - whole["MemAvailable"] - guests) >> 10


def _sizes(path: Path) -> dict[str, int]:
    """Return the kilobytes a file of the kernel names."""
    lines = (line.split() for line in path.read_text("utf-8").splitlines())
    return {
        words[0].rstrip(":"): int(words[1])
        for words in lines
        if len(words) == 3 and words[2] == "kB"
    }


class Gauge:
    """Remembers the most memory that was in use at once."""

    def __init__(self) -> None:
        self.peak = 0
        self._over = threading.Event()
        self._thread = threading.Thread(target=self._watch, daemon=True)

    def __enter__(self) -> Gauge:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._over.set()
        self._thread.join()

    def _watch(self) -> None:
        while not self._over.wait(0.5):
            self.peak = max(self.peak, memory_in_use())


def _layout(installation: Path) -> tuple[str, ...]:
    """Return the files of an installation, two levels deep: deeper is data."""
    found = [*installation.glob("*"), *installation.glob("*/*")]
    names = [path.relative_to(installation) for path in found]
    return tuple(sorted(str(name) for name in names if name.parts[0] not in _GROWS))


class Guest:
    """The virtual machine of a workspace, asked past everything that is tested."""

    def __init__(self, workspace: str) -> None:
        self.domain = f"opencuria-workspace-{workspace}"
        # The key of the runner, a service of root.
        self._key = Path("~root/.local/share/opencuria/ssh/runner_key").expanduser()

    def _address(self) -> str:
        # The guest has a fixed address, libvirt handed out none.
        shown = ["virsh", "--quiet", "domifaddr", "--source", "arp", self.domain]
        lines = ask(shown, fails=True).splitlines()
        return lines[0].split()[-1].partition("/")[0] if lines else ""

    def run(self, command: str, *, fails: bool = False) -> str:
        """Run a command in the guest and return its output."""
        address = wait_for("the address of the guest", self._address, 60)
        options = ["StrictHostKeyChecking=no", "UserKnownHostsFile=/dev/null"]
        options += ["LogLevel=ERROR", "ConnectTimeout=10"]
        flags = [part for option in options for part in ("-o", option)]
        argv = ["ssh", "-i", str(self._key), *flags, f"root@{address}", command]
        return ask(argv, fails=fails)

    def brokers(self, seconds: float) -> int:
        """Return how many processes hold what was started *seconds* ago or earlier."""
        shown = "ps -eo etimes=,args= | awk '/import marshal,[s]ys/ {print $1}'"
        return sum(int(age) > seconds for age in self.run(shown).split())

    def memory(self) -> Json:
        """Return how much memory the guest has and holds, in megabytes."""
        total, used = self.run("free -m | awk '/^Mem/ {print $2, $3}'").split()
        return {"total": int(total), "used": int(used)}


def require(reason: str) -> None:
    """Stop when there is a *reason* not to run here.

    Raises:
        ReleaseError: There is one.
    """
    if reason:
        raise ReleaseError(reason)
