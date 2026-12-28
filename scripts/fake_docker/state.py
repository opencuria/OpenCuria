"""What exists on the fake Docker host and what answers there.

Containers, volumes, networks and images are files below ``$FAKE/docker``. Files in
``$FAKE/fail`` make things go wrong.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import select
import signal
import sys
from hashlib import sha256
from pathlib import Path

FAKE = Path(os.environ["FAKE"])
STATE = FAKE / "docker"
CONTAINERS, IMAGES = STATE / "containers", STATE / "images"
VOLUMES, NETWORKS = STATE / "volumes", STATE / "networks"
INSTALL_DIR = Path("/opt/opencuria")  # where the tests crash an update
RELEASE_PROJECT = re.compile(r"-(src-[0-9a-f]+|\d+-\d+(-dev-\d+)?)$")
WORKERS = "execution"
PROXIES = {"gateway", "proxy"}
ACTIVE_WORKER = STATE / "active-worker"  # its release
WORKER_RANKS = STATE / "worker-ranks"  # releases, each supersedes those before it
LOST = STATE / "lost"  # containers that "ls" shows and nothing else knows
CONTAINER_FILES = Path("/var/lib/docker/containers")


class DockerError(Exception):
    """A command that fails the way Docker does: message and exit status."""

    def __init__(self, message: str, status: int = 1) -> None:
        super().__init__(message)
        self.status = status


def fails(what: str, release: str = "") -> bool:
    """Whether the test wants this to fail, for every release or the named ones."""
    file = FAKE / "fail" / what
    if not file.exists():
        return False
    names = file.read_text().split()
    return not names or release in names


def out(text: str) -> None:
    """Print one line of the command's output."""
    sys.stdout.write(f"{text}\n")


def note(name: str, line: str) -> None:
    """Append a line to a file of the test."""
    with (FAKE / name).open("a") as file:
        file.write(line.replace("\n", " ") + "\n")


# -- objects -----------------------------------------------------------------------


class Container:
    """One container, stored as JSON under its name."""

    def __init__(
        self, name: str, image: str, project: str = "", service: str = ""
    ) -> None:
        self.name = name
        self.image = image
        self.project = project
        self.service = service
        self.release = ""
        self.oneoff = False
        self.running = True
        self.status = "running"
        self.restarts = 0
        self.restart = "unless-stopped"
        self.hash = ""
        self.revision = ""
        self.redis_password = ""
        self.ports: list[str] = []
        self.published: dict[str, str] = {}  # "8000/tcp": ADDRESS:PORT of the host
        self.away_address = ""  # a published address that this host does not have
        self.broken = False
        self.directory = ""  # of its Compose project
        self.standby = False  # a worker that joined while another one was active
        self.away = 0  # how often it is asked for before it has joined or answers

    @property
    def kept_up(self) -> bool:
        """Whether Docker calls it running, as it does one that keeps crashing."""
        return self.running or self.status == "restarting"

    def caddyfile(self) -> Path:
        """Return the file that a Caddy container has mounted."""
        directory = "gateway/" if self.service == "gateway" else ""
        return Path(self.directory) / f"{directory}Caddyfile"

    def loaded(self) -> Path:
        """Return what Caddy runs with, which changes only with a reload."""
        return STATE / f"loaded-{self.name}"

    def save(self) -> None:
        """Write the container's file."""
        (CONTAINERS / self.name).write_text(json.dumps(vars(self)))

    def remove(self) -> None:
        """Delete the container."""
        (CONTAINERS / self.name).unlink()
        REMOVED.append(self)

    def lose(self) -> None:
        """Leave what a power failure leaves of a container that was being removed."""
        self.name = f"lost-{self.name}"
        LOST.mkdir(exist_ok=True)
        (LOST / self.name).write_text(json.dumps(vars(self)))
        (CONTAINER_FILES / self.name).mkdir(parents=True, exist_ok=True)

    def rename(self, name: str) -> None:
        """Give it another name."""
        (CONTAINERS / self.name).unlink()
        self.name = name
        self.save()

    def stop(self) -> None:
        """End its process."""
        if self.running:
            self.running, self.status = False, "exited"
            self.save()

    def start(self) -> None:
        """Run it, unless its ports are taken or the test makes it crash."""
        if self.running:
            return
        if self.away_address:
            raise DockerError(
                f"failed to bind host port {self.away_address}: "
                "cannot assign requested address"
            )
        for other in containers():
            taken = set(self.ports) & set(other.ports)
            if other.running and taken:
                raise DockerError(
                    f"Bind for {min(taken)} failed: port is already allocated"
                )
        if fails("start", self.service) or fails("start", self.image):
            raise DockerError(f"Error response from daemon: cannot start {self.name}")
        crashes = (
            self.broken
            or fails(f"crash-{self.service}", self.release)
            or fails("crash", self.image)
        )
        self.running, self.status = not crashes, "running"
        if crashes:
            self.status, self.restarts = "restarting", 3
        elif self.service in PROXIES:
            self.loaded().write_text(self.caddyfile().read_text())
        elif self.service == WORKERS:
            join_worker(self.release)
            self.standby = ACTIVE_WORKER.read_text() != self.release
        self.save()


REMOVED: list[Container] = []  # by this command


def load(file: Path) -> Container:
    """Read a container's file."""
    container = Container("", "")
    vars(container).update(json.loads(file.read_text()))
    return container


def containers() -> list[Container]:
    """Return every container of the host, by name."""
    return [load(file) for file in sorted(CONTAINERS.iterdir())]


def lost_containers() -> list[Container]:
    """Return the containers Docker lost in a power failure."""
    return [load(file) for file in sorted(LOST.glob("*"))]


def find(name: str) -> Container:
    """Return the container with this name (also used as ID)."""
    if not name or not (CONTAINERS / name).exists():
        raise DockerError(f"Error response from daemon: No such container: {name}")
    return load(CONTAINERS / name)


def service(project: str, name: str) -> Container | None:
    """Return a service's container in a project, the running one before others."""
    found = [
        container
        for container in containers()
        if (container.project, container.service, container.oneoff)
        == (project, name, False)
    ]
    return next((c for c in found if c.running), found[0] if found else None)


def image_id(reference: str) -> str:
    """Return the ID behind a reference; a digest is its own ID here."""
    if "@sha256:" in reference:
        return reference.split("@")[1]
    if reference.startswith("sha256:"):
        return reference
    tags = FAKE / "tags"  # raised by a test: the tag names a newer image
    build = tags.read_text() if tags.exists() else ""
    return "sha256:" + sha256(f"{reference}{build}".encode()).hexdigest()


def pull(reference: str) -> None:
    """Add an image to the host."""
    if fails("pull"):
        raise DockerError("Error response from daemon: pull access denied")
    file = IMAGES / image_id(reference)[7:]
    names = set(file.read_text().split()) if file.exists() else set[str]()
    repository = re.split(r"@|:(?=[^/]*$)", reference)[0]
    names |= {reference, f"{repository}@{image_id(reference)}"}
    file.write_text("\n".join(sorted(names)))


# -- who serves ---------------------------------------------------------------------


def upstream(name: str) -> Container | None:
    """Return the container behind the gateway or, before releases, of the project."""
    gateway = service("opencuria", "gateway")
    if gateway and gateway.running:
        if fails("gateway", gateway.image):
            return None
        file = gateway.caddyfile().parent / "active.release"
        return service(f"opencuria-{file.read_text()}", name) if file.exists() else None
    unversioned = service("opencuria", name)
    return unversioned if unversioned and unversioned.ports else None


def healthy(container: Container | None) -> bool:
    """Whether a backend or web app answers."""
    if not container or not container.running or container.away:
        return False
    if container.service == "webapp":
        return not fails("webapp", container.release)
    database = [service("opencuria", name) for name in ("db", "redis")]
    return all(c and c.running for c in database) and not fails(
        "unhealthy", container.release
    )


def serving() -> str:
    """Name the release that answers on both ports, or nothing."""
    backend, webapp = upstream("backend"), upstream("webapp")
    if backend and webapp and healthy(backend) and healthy(webapp):
        return (
            backend.release or "unversioned"
            if backend.release == webapp.release
            else ""
        )
    return ""


# -- execution workers ----------------------------------------------------------------


def runs_of(release: str) -> int:
    """How many runs its worker still executes; paused ones do not count."""
    file = FAKE / "runs" / release
    if not file.exists():
        return 0
    count, *stubborn = file.read_text().split()
    return 0 if (STATE / "paused").exists() and not stubborn else int(count)


def workers() -> list[Container]:
    """Return the running workers of the releases."""
    return [
        c
        for c in containers()
        if c.service == WORKERS and c.running and RELEASE_PROJECT.search(c.project)
    ]


def activate_worker(release: str) -> None:
    """Give the work to the worker of a release, which supersedes all others."""
    ranks = WORKER_RANKS.read_text().split() if WORKER_RANKS.exists() else []
    ranks = [*(rank for rank in ranks if rank != release), release]
    WORKER_RANKS.write_text(" ".join(ranks))
    ACTIVE_WORKER.write_text(release)


def join_worker(release: str) -> None:
    """Start a worker: it takes the work, except from a release that superseded it."""
    ranks = WORKER_RANKS.read_text().split() if WORKER_RANKS.exists() else []
    active = ACTIVE_WORKER.read_text() if ACTIVE_WORKER.exists() else ""
    if release not in ranks:
        activate_worker(release)
    elif active not in ranks[ranks.index(release) :] or active not in {
        worker.release for worker in workers()
    }:
        ACTIVE_WORKER.write_text(release)


def settle_workers() -> None:
    """End replaced workers; without the active one another takes over."""
    file = ACTIVE_WORKER
    alive = workers()
    if not alive:
        return
    if not file.exists() or file.read_text() not in {c.release for c in alive}:
        file.write_text(alive[-1].release)
    for worker in alive:
        if worker.release == file.read_text():
            worker.standby, worker.away = False, 0
            worker.save()
        elif worker.standby or runs_of(worker.release) or fails("drain"):
            continue
        elif worker.restart == "no":
            worker.stop()
        else:  # It ends too, and Docker starts it again.
            worker.standby, worker.away = True, 2
            worker.save()


# -- crashes and signals at a chosen moment -------------------------------------------------


def maybe_kill(moment: str) -> bool:
    """End the installer when the test asked for it at this moment.

    ``$FAKE/kill_at`` holds a signal and the moment: ``call N before``, ``call N
    after``, ``migration`` or words of a command. ``POWER`` ends every process of the
    test's namespace, as a host does that loses power; ``SESSION`` ends every installer,
    as a full memory may; ``DOWN`` only stops Docker. A first line ``WAIT`` with a
    moment of its own arms the second one.
    Returns whether it did.
    """
    file = FAKE / "kill_at"
    if not file.exists():
        return False
    line, _, armed = file.read_text().strip().partition("\n")
    name, _, wanted = line.partition(" ")
    if wanted not in moment:
        return False
    if name == "WAIT":
        file.write_text(armed)
        return False
    file.unlink()
    if name == "DOWN":
        (STATE / "up").unlink()
        raise DockerError("Cannot connect to the Docker daemon at unix:///docker.sock.")
    if name == "POWER":
        for container in REMOVED:
            container.lose()
        os.kill(-1, signal.SIGKILL)
        os._exit(1)
    if name == "SESSION":
        for process in Path("/proc").glob("[0-9]*/cmdline"):
            with contextlib.suppress(OSError):
                command = process.read_bytes()
                if b"install.sh\0" in command and b"/supervise\0" not in command:
                    os.kill(int(process.parent.name), signal.SIGKILL)
        return True
    lock = INSTALL_DIR / "update/lock"  # names the process that holds it
    os.kill(int(lock.read_text().split()[0]), signal.Signals[name])
    # The installer ends this command, as it would a real one.
    select.select([], [], [], 0.3)
    return True
