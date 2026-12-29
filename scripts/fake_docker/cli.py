"""The commands of the fake ``docker``.

The host knows which release answers on the host's ports and which worker is active, so a
test can tell whether an update ever left nothing serving (``$FAKE/outages``). An
unknown command is an error, never ignored.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable, Iterable
from pathlib import Path

from fake_docker.compose import compose
from fake_docker.execute import execute
from fake_docker.state import (
    FAKE,
    IMAGES,
    INSTALL_DIR,
    PROXIES,
    REMOVED,
    STATE,
    Container,
    DockerError,
    containers,
    fails,
    find,
    healthy,
    image_id,
    lost_containers,
    maybe_kill,
    note,
    out,
    pull,
    serving,
    settle_workers,
    upstream,
)

Handler = Callable[[list[str]], None]

TEMPLATES: dict[str, Callable[[Container], str]] = {
    "{{.State.Running}}": lambda c: "true" if c.kept_up else "false",
    "{{.State.Status}} {{.RestartCount}}": lambda c: f"{c.status} {c.restarts}",
    "{{.RestartCount}}": lambda c: str(c.restarts),
    "{{.State.Pid}}": lambda _: "1",
    "{{.Id}}": lambda c: c.name,
    "{{.Name}}": lambda c: f"/{c.name}",
    "{{.Image}}": lambda c: image_id(c.image),
    "{{.Config.Image}}": lambda c: c.image,
    '{{index .Config.Labels "opencuria.revision"}}': lambda c: c.revision,
    '{{index .Config.Labels "com.docker.compose.config-hash"}}': lambda c: c.hash,
    "{{range .Config.Env}}{{println .}}{{end}}": lambda c: (
        f"{image_env(c.image)}\nREDISCLI_AUTH={c.redis_password}"
    ),
    '{{.Label "com.docker.compose.project"}}': lambda c: c.project,
    '{{.Label "opencuria.release"}}': lambda c: c.release,
    '{{.Label "com.docker.compose.project.working_dir"}}': lambda c: c.directory,
    "{{.ID}} {{.Names}}": lambda c: f"{c.name} {c.name}",
}


def image_env(reference: str) -> str:
    """Return the environment of an image: PostgreSQL's names its major version."""
    match = re.search(r"postgres:(\d+)", reference)
    return f"PATH=/bin\nPG_MAJOR={match.group(1)}" if match else "PATH=/bin"


def repository(reference: str) -> str:
    """Return a reference without its tag or digest."""
    return re.split(r"@|:(?=[^/]*$)", reference)[0]


def filters_of(args: list[str]) -> list[str]:
    """Return the values of every ``--filter``."""
    return [args[i + 1] for i, a in enumerate(args) if a == "--filter"]


def names_of(args: list[str]) -> list[Container]:
    """Return the containers a command names, options and seconds left out."""
    return [find(a) for a in args if not a.startswith("-") and not a.isdigit()]


# -- docker container ------------------------------------------------------------------


def matches(container: Container, condition: str) -> bool:
    """Whether a container passes one ``--filter``."""
    key, _, value = condition.partition("=")
    if key == "status":
        return container.status == value
    if key == "ancestor":
        return image_id(container.image) == value
    label, has_value, value = value.partition("=")
    labels = {
        "com.docker.compose.project": container.project,
        "com.docker.compose.service": container.service,
        "com.docker.compose.oneoff": str(container.oneoff) if container.project else "",
        "opencuria.release": container.release,
    }
    return labels[label] == value if has_value else bool(labels[label])


def container_ls(args: list[str]) -> None:
    """List containers."""
    shown = TEMPLATES[args[args.index("--format") + 1]] if "--format" in args else None
    everything = any(re.match(r"-\w*a", a) for a in args)
    for container in [*containers(), *lost_containers()]:
        if not everything and not container.kept_up:
            continue
        if all(matches(container, condition) for condition in filters_of(args)):
            out(shown(container) if shown else container.name)


def on_each(names: Iterable[str], act: Callable[[Container], None]) -> None:
    """Act on containers, then name every unknown one."""
    unknown: list[str] = []
    for name in names:
        try:
            act(find(name))
        except DockerError as error:
            unknown.append(str(error))
    if unknown:
        raise DockerError("\n".join(unknown))


def container_inspect(args: list[str]) -> None:
    """Print a value of containers."""

    def show(container: Container) -> None:
        out(TEMPLATES[args[1]](container))
        if container.status == "restarting":
            container.restarts += 1
            container.save()

    on_each(args[2:], show)


def container_start(args: list[str]) -> None:
    """Start containers."""
    for container in names_of(args):
        container.start()


def container_stop(args: list[str]) -> None:
    """Stop containers."""
    for container in names_of(args):
        container.stop()


def container_restart(args: list[str]) -> None:
    """Restart containers."""
    container_stop(args)
    container_start(args)


def container_rm(args: list[str]) -> None:
    """Remove containers."""

    def remove(container: Container) -> None:
        container.stop()
        container.remove()

    on_each((a for a in args if a != "-f"), remove)


def container_update(args: list[str]) -> None:
    """Change whether a container restarts by itself."""
    container = find(args[2])
    container.restart = args[1]
    container.save()


def container_rename(args: list[str]) -> None:
    """Give a container another name."""
    find(args[0]).rename(args[1])


def container_port(args: list[str]) -> None:
    """Print the published ports, or where one of them answers (NAME 8000/tcp)."""
    container = find(args[0])
    if len(args) == 1:
        for port in container.ports:
            out(f"{port}/tcp -> 0.0.0.0:{port}")
    elif container.running and args[1] in container.published:
        out(container.published[args[1]])
    else:
        raise DockerError(f"no public port '{args[1]}' published for {args[0]}")


def container_logs(args: list[str]) -> None:
    """Print something that names the container."""
    container = find(args[-1])
    out(f"log of {container.name}")
    if container.name == "opencuria_push_proxy":
        out('{"event": "ConfigError: APNS_PRIVATE_KEY_FILE must contain a key"}')


def container_exec(args: list[str]) -> None:
    """Run a command in a container."""
    while args[0].startswith("-"):
        args = args[2:] if args[0] == "-e" else args[1:]
    name, *command = args
    execute(find(name), command[2:] if command[0] == "timeout" else command)


# -- docker image, volume and network -----------------------------------------------------


def image_ls(args: list[str]) -> None:
    """List the images of the repositories in the filters."""
    wanted = {f.removeprefix("reference=") for f in filters_of(args)}
    for file in sorted(IMAGES.iterdir()):
        if wanted & {repository(name) for name in file.read_text().split()}:
            out(f"sha256:{file.name}")


def image_inspect(args: list[str]) -> None:
    """Print a value of an image; fail without it."""
    file = IMAGES / image_id(args[-1])[7:]
    if not file.exists():
        raise DockerError(f"Error response from daemon: No such image: {args[-1]}")
    template = args[1] if args[0] == "--format" else ""
    names = file.read_text().split()
    if "RepoDigests" in template:
        out("\n".join(name for name in names if "@" in name))
    elif template == "{{.Id}}":
        out(f"sha256:{file.name}")
    elif "Config.Env" in template:
        out(image_env(" ".join(names)))


def image_rm(args: list[str]) -> None:
    """Remove images that no container uses."""
    used = {image_id(container.image) for container in containers()}
    for image in (image_id(a) for a in args if a != "-f"):
        if image in used:
            raise DockerError("conflict: image is being used by a container")
        (IMAGES / image[7:]).unlink(missing_ok="-f" in args)


def named(directory: Path) -> dict[str, Handler]:
    """Return the commands of volumes and networks: files that hold their project."""

    def ls(args: list[str]) -> None:
        project = filters_of(args)[0].rsplit("=", 1)[1]
        for file in sorted(directory.iterdir()):
            if file.read_text() == project:
                out(file.name)

    def inspect(args: list[str]) -> None:
        if not (directory / args[0]).exists():
            raise DockerError(f"no such object: {args[0]}")

    def create(args: list[str]) -> None:
        project = args[args.index("--label") + 1].rsplit("=", 1)[1]
        (directory / args[-1]).write_text(project)

    def rm(args: list[str]) -> None:
        for name in (a for a in args if a != "-f"):
            (directory / name).unlink(missing_ok="-f" in args)

    return {"ls": ls, "inspect": inspect, "create": create, "rm": rm}


# -- commands ------------------------------------------------------------------------------


def info(args: list[str]) -> None:
    """Answer, with the data directory when asked for it."""
    if args:
        out("/var/lib/docker")


def run(args: list[str]) -> None:
    """Run ``caddy validate`` in a container of its own."""
    container = Container("validate", "caddy", "", "gateway")
    mounted = args[args.index("-v") + 1].partition(":")[0]
    container.directory = str(Path(mounted).parent)
    command = args.index("caddy")
    if fails("run", args[command - 1]):
        raise DockerError(f"cannot run {args[command - 1]}")
    execute(container, args[command:])


def answers(args: list[str]) -> None:
    """For the fake curl: whether ADDRESS:PORT of this host answers."""
    asked, _, port = args[0].rpartition(":")
    published = [
        inside
        for container in containers()
        if container.running
        for inside, address in container.published.items()
        if address.endswith(f":{port}")
        and address.startswith("[") == asked.startswith("[")
    ]
    name = "webapp" if published == ["8080/tcp"] else "backend"
    if not published or not healthy(upstream(name)):
        raise DockerError("", 7)


def ports(_args: list[str]) -> None:
    """For the fake ss: the ports that containers hold."""
    for container in containers():
        if container.running:
            out("\n".join(container.ports))


def lose(args: list[str]) -> None:
    """For the tests: a power failure right after a container was made."""
    container = find(args[0])
    container.remove()
    container.lose()


def reboot(_args: list[str]) -> None:
    """For the tests: the host lost power and Docker starts what ran before.

    ``$FAKE/slow_boot``: how often an API is then asked in its container before it
    answers. Through the gateway a request takes its whole time limit until then.
    """
    slow = FAKE / "slow_boot"
    ran = [c for c in containers() if c.running and not c.oneoff and c.restart != "no"]
    for container in containers():
        container.stop()
    for container in ran:
        started = find(container.name)
        started.start()
        if started.service == "backend" and slow.exists():
            started.away = int(slow.read_text())
            started.save()


def add(args: list[str]) -> None:
    """For the tests: add a running container (NAME IMAGE PROJECT SERVICE [PORT...])."""
    name, image, project, service, *ports = args
    pull(image)
    container = Container(name, image, project, service)
    container.ports = ports
    container.published = {f"{port}/tcp": f"0.0.0.0:{port}" for port in ports}
    container.directory = str(INSTALL_DIR)
    if service in PROXIES:
        container.loaded().write_text(container.caddyfile().read_text())
    container.save()


#: For the tests themselves: never logged, counted or interrupted.
INTERNAL: dict[str, Handler] = {
    "add": add,
    "answers": answers,
    "lose": lose,
    "ports": ports,
    "reboot": reboot,
    "serving": lambda _: out(serving()),
}
COMMANDS: dict[str, Handler] = {
    "info": info,
    "pull": lambda args: pull(args[0]),
    "run": run,
    "compose": compose,
}
GROUPS: dict[str, dict[str, Handler]] = {
    "container": {
        "ls": container_ls,
        "inspect": container_inspect,
        "start": container_start,
        "stop": container_stop,
        "restart": container_restart,
        "rm": container_rm,
        "update": container_update,
        "port": container_port,
        "rename": container_rename,
        "logs": container_logs,
        "exec": container_exec,
    },
    "image": {"ls": image_ls, "inspect": image_inspect, "rm": image_rm},
    "volume": named(STATE / "volumes"),
    "network": named(STATE / "networks"),
}


def dispatch(args: list[str]) -> None:
    """Run one ``docker`` command line."""
    handler = GROUPS.get(args[0], {}).get(args[1] if len(args) > 1 else "")
    if handler:
        handler(args[2:])
        return
    handler = INTERNAL.get(args[0]) or COMMANDS.get(args[0])
    if not handler:
        raise DockerError(f"unexpected: docker {' '.join(args)}", 2)
    handler(args[1:])


def counted(args: list[str]) -> None:
    """Run a command of the installer, which a test may kill before or after it."""
    counter = STATE / "count"
    count = int(counter.read_text()) + 1 if counter.exists() else 1
    counter.write_text(str(count))
    line = " ".join(args)
    maybe_kill(f"call {count} before {line} ")
    try:
        dispatch(args)
    finally:
        settle_workers()
        if (FAKE / "watch").exists() and not serving():
            note("outages", line)
        maybe_kill(f"call {count} after {line} ")


def main(args: list[str]) -> int:
    """Run one command line and return its exit status."""
    REMOVED.clear()
    if args[:2] == ["compose", "version"]:
        out("Docker Compose version v2.30.0")
        return 0
    if args[0] not in INTERNAL:
        note("calls", f"docker {' '.join(args)}")
    if not (STATE / "up").exists() or fails("docker"):
        sys.stderr.write(
            "Cannot connect to the Docker daemon at unix:///docker.sock.\n"
        )
        return 1
    try:
        (dispatch if args[0] in INTERNAL else counted)(args)
    except DockerError as error:
        sys.stderr.write(f"{error}\n")
        return error.status
    return 0
