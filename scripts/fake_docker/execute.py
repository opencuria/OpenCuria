"""Commands the installer runs inside containers of the fake host."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path

from fake_docker.state import (
    ACTIVE_WORKER,
    FAKE,
    STATE,
    WORKERS,
    Container,
    DockerError,
    activate_worker,
    containers,
    fails,
    healthy,
    note,
    out,
    runs_of,
    service,
)

PAUSED = STATE / "paused"


# -- manage.py -------------------------------------------------------------------------


def execution_status(_args: list[str]) -> None:
    """Print the live workers."""
    active = ACTIVE_WORKER.read_text() if ACTIVE_WORKER.exists() else ""
    workers: list[dict[str, object]] = []
    for worker in containers():
        if worker.service != WORKERS or not worker.running or not worker.release:
            continue
        if worker.away:
            worker.away -= 1
            worker.save()
            continue
        state = "standby" if worker.standby else "draining"
        if worker.release == active:
            state = "active"
        runs = runs_of(worker.release)
        workers.append(
            {"release": worker.release, "state": state, "alive": True, "runs": runs}
        )
    out(json.dumps({"workers": workers, "unowned_runs": 0}, indent=2))


def execution_activate(args: list[str]) -> None:
    """Give the work to a live worker."""
    worker = service(f"opencuria-{args[0].replace('.', '-')}", WORKERS)
    if not worker or not worker.running or worker.away:
        raise DockerError(f"CommandError: no live execution worker {args[0]}")
    activate_worker(args[0])


def runner_versions(_args: list[str]) -> None:
    """Print what the test wrote; a backend without the command fails."""
    file = FAKE / "runner_versions"
    if not file.exists():
        raise DockerError("Unknown command: 'runner_versions'")
    out(file.read_text())


def bootstrap_deployment(args: list[str]) -> None:
    """Note how the first account was created."""
    note("bootstrap", " ".join(args))


MANAGE: dict[str, Callable[[list[str]], None]] = {
    "execution_status": execution_status,
    "execution_pause": lambda _: PAUSED.touch(),
    "execution_resume": lambda _: PAUSED.unlink(missing_ok=True),
    "execution_activate": execution_activate,
    "runner_versions": runner_versions,
    "bootstrap_deployment": bootstrap_deployment,
}


# -- commands --------------------------------------------------------------------------


def http_status(container: Container, args: list[str]) -> None:
    """Answer the installer's request from inside a backend container."""
    host, port, path = args[0], args[1], args[2]
    if container.away:
        container.away -= 1
        container.save()
        return
    if not healthy(container):
        return
    status = "200"
    if port == "80":
        webapp = service(f"opencuria-{host.removeprefix('webapp-')}", "webapp")
        status = "200" if healthy(webapp) else "502"
    elif path != "/api/v1/health/":
        status = "500" if fails("smoke") else "404"
    sys.stdout.write(status)


def check_caddyfile(file: Path) -> None:
    """Accept a Caddyfile whose blocks are complete."""
    text = file.read_text()
    if text.count("{") != text.count("}") or "INVALID" in text or not text.strip():
        raise DockerError(f"Error: adapting config using caddyfile: {file.name}")


def caddy(container: Container, args: list[str]) -> None:
    """Check a new Caddyfile or take it over, noting whether it changed."""
    file = container.caddyfile()
    if args[0] == "validate":
        name = Path(args[args.index("--config") + 1]).name
        check_caddyfile(file.with_name(name))
        return
    check_caddyfile(file)
    loaded = container.loaded()
    if loaded.read_text() != file.read_text():
        note("caddy_reloads", container.name)
    loaded.write_text(file.read_text())


def cat(container: Container, args: list[str]) -> None:
    """Print a file of the gateway."""
    sys.stdout.write(container.caddyfile().with_name(Path(args[0]).name).read_text())


def pg_dump(_container: Container, _args: list[str]) -> None:
    """Write a backup."""
    if fails("backup"):  # word for word, with its line breaks and its tab
        raise DockerError(
            'pg_dump: error: connection to server on socket "/run/.s.PGSQL.5432" failed: '
            "No such file or directory\n\tIs the server running locally?"
        )
    out("dump of the database")


def pg_restore(_container: Container, _args: list[str]) -> None:
    """Read a backup."""
    if "dump" not in sys.stdin.read():
        raise DockerError("pg_restore: error: did not find magic string")


def psql(_container: Container, args: list[str]) -> None:
    """Answer the question for the size of the database, in MB."""
    if "pg_database_size" in args[-1]:
        size = FAKE / "db_mb"
        out(size.read_text().strip() if size.exists() else "12")


def manage(container: Container, args: list[str]) -> None:
    """Run ``manage.py`` in a backend container."""
    if args[0] != "manage.py" or args[1] not in MANAGE:
        raise DockerError(f"Unknown command: {' '.join(args)}")
    if fails(f"manage-{args[1]}", container.release):
        raise DockerError(f"CommandError: {args[1]}")
    MANAGE[args[1]](args[2:])


PROGRAMS: dict[str, Callable[[Container, list[str]], None]] = {
    # bash -c SCRIPT _ HOST PORT PATH [JSON]
    "bash": lambda container, args: http_status(container, args[3:]),
    "python": manage,
    "caddy": caddy,
    "cat": cat,
    "pg_dump": pg_dump,
    "pg_restore": pg_restore,
    "psql": psql,
    "pg_isready": lambda _container, _args: None,
    "redis-cli": lambda _container, _args: out("PONG"),
}


def execute(container: Container, command: list[str]) -> None:
    """Run a command in a container."""
    if not container.running:
        raise DockerError(
            f"Error response from daemon: {container.name} is not running"
        )
    program, *args = command
    if program not in PROGRAMS:
        raise DockerError(f"unexpected in {container.name}: {' '.join(command)}", 2)
    PROGRAMS[program](container, args)
