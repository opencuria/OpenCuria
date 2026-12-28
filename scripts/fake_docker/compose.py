"""``docker compose`` on the fake host: projects read from the real Compose files."""

from __future__ import annotations

import os
import re
from hashlib import sha256
from pathlib import Path

from fake_docker.state import (
    FAKE,
    IMAGES,
    NETWORKS,
    STATE,
    Container,
    DockerError,
    fails,
    image_id,
    lost_containers,
    maybe_kill,
    note,
    out,
    pull,
    service,
)

VARIABLE = re.compile(r"\$\{(\w+)(?:(:?[-?])((?:[^{}]|\{[^{}]*\})*))?\}")


class Project:
    """A Compose project: its files with the values of the environment."""

    def __init__(self, name: str, directory: Path, files: list[Path]) -> None:
        self.name = name
        self.directory = directory
        self.files = files
        self.env: dict[str, str] = {}
        self.profiles: list[str] = []

    def fill(self, text: str) -> str:
        """Replace ``${NAME}``, ``${NAME:-default}`` and ``${NAME:?message}``."""

        def value(match: re.Match[str]) -> str:
            name, kind, rest = match.group(1), match.group(2) or "", match.group(3)
            found = self.env.get(name)
            if found or (found is not None and not kind.startswith(":")):
                return found
            if kind.endswith("?"):
                raise DockerError(
                    f"required variable {name} is missing a value: {rest}"
                )
            return self.fill(rest) if kind else ""

        return VARIABLE.sub(value, text)

    def blocks(self) -> dict[str, str]:
        """Return the text of every service, anchors included."""
        found: dict[str, str] = {}
        anchors: dict[str, str] = {}
        for file in self.files:
            section = name = ""
            lines = [
                line
                for line in file.read_text().splitlines()
                if line.strip() and not line.lstrip().startswith("#")
            ]
            for number, line in enumerate(lines):
                if line[0] != " ":
                    section = line.partition(":")[0]
                    continue
                if section != "services":
                    continue
                if re.match(r"  \S", line):
                    name = line.strip().rstrip(":")
                    continue
                found[name] = found.get(name, "") + line + "\n"
                if anchor := re.search(r": &(\w+)$", line):
                    anchors[anchor.group(1)] = _nested(lines[number:])
        return {
            name: text + "".join(anchors[a] for a in re.findall(r"\*(\w+)", text))
            for name, text in found.items()
        }

    def service_text(self, name: str) -> str:
        """Return the finished text of one service."""
        blocks = self.blocks()
        if name not in blocks:
            raise DockerError(f"no such service: {name}")
        return self.fill(blocks[name])

    def create(
        self, name: str, container: str = "", *, oneoff: bool = False
    ) -> Container:
        """Create a service's container without starting it."""
        text = self.service_text(name)
        reference = _value(text, "image")
        # Compose pulls what is missing; the installer pulls tags itself.
        if not (IMAGES / image_id(reference)[7:]).exists():
            pull(reference)
        default = f"{self.name}-{name}-1"
        created = Container(
            container or _value(text, "container_name") or default,
            reference,
            self.name,
            name,
        )
        created.running, created.status = False, "created"
        created.release = _value(text, "opencuria.release")
        created.oneoff = oneoff
        created.hash = sha256(text.encode()).hexdigest()
        created.revision = _value(text, "opencuria.revision").strip('"')
        created.redis_password = _value(text, "REDISCLI_AUTH")
        created.published = {} if oneoff else _published(text)
        created.ports = sorted(
            {address.rpartition(":")[2] for address in created.published.values()}
        )
        away = re.search(r"- (203\.0\.113\.\d+:\d+):", "" if oneoff else text)
        created.away_address = away.group(1) if away else ""
        created.broken = (name, "broken.example") in {
            ("backend", self.env.get("SMTP_HOST")),
            ("execution", self.env.get("SMTP_SENDER")),
        }
        created.directory = str(self.directory)
        self._create_shared(text)
        created.save()
        return created

    def replace(self, current: Container) -> Container:
        """Create a service's new container beside the current one, which then goes."""
        name = current.name
        created = self.create(current.service, f"{'0' * 12}_{name}")
        if maybe_kill(f"replacing {name} "):
            raise DockerError("canceled", 130)  # whoever ends the step ends Compose
        current.stop()
        current.remove()
        created.rename(name)
        return created

    def _create_shared(self, text: str) -> None:
        """Create the volumes and networks a service uses, unless they are external."""
        names = {
            line.strip().partition(":")[0]: kind
            for file in self.files
            for kind in ("volumes", "networks")
            for line in _section(file.read_text(), kind)
            if not re.search(r"external: true", file.read_text())
        }
        for name, kind in names.items():
            if re.search(rf"- {name}\b", text):
                (STATE / kind / f"{self.name}_{name}").write_text(self.name)

    def up(self, args: list[str]) -> None:
        """Create, renew and start services."""
        flags = {a for a in args if a.startswith("-")}
        names = [a for a in args if not a.startswith("-") and not a.isdigit()]
        for name in names or self._default_services():
            current = service(self.name, name)
            wanted = sha256(self.service_text(name).encode()).hexdigest()
            if current and "--no-recreate" not in flags and current.hash != wanted:
                current = self.replace(current)
            current = current or self.create(name)
            if "--no-start" not in flags:
                current.start()
        if "--wait" in flags and self.name == "opencuria-push":
            self._check_push_proxy()

    def _default_services(self) -> list[str]:
        return [
            name
            for name, text in self.blocks().items()
            if "profiles:" not in text
            or set(self.profiles) & set(_items(text, "profiles"))
        ]

    def _check_push_proxy(self) -> None:
        keys = self.directory / "secrets/handle_keys"
        if not keys.exists() or not keys.read_text():
            raise DockerError(
                "PUSH_PROXY_HANDLE_KEYS_FILE must point to a readable file"
            )
        network = self.env.get("CONTROL_PLANE_NETWORK", "")
        colocated = any(f.name == "compose.colocated.yml" for f in self.files)
        if colocated and not (NETWORKS / network).exists():
            raise DockerError(f"network {network} declared as external, but not found")
        proxy = service(self.name, "push-proxy")
        if not proxy or fails("push", proxy.image):
            raise DockerError("container opencuria_push_proxy is unhealthy")

    def run(self, args: list[str]) -> None:
        """Run a one-off container: the migration or a try of new settings."""
        name = args[args.index("--name") + 1]
        container = self.create("backend", name, oneoff=True)
        container.start()
        if "migrate" not in args:
            return
        failures = FAKE / "fail/migrate"
        lines = failures.read_text().splitlines() if failures.exists() else []
        # Killed in the middle, the container of a real migration would go on.
        maybe_kill("migration")
        container.remove()
        if lines:
            failures.write_text("\n".join(lines[1:]))
            out(lines[0])
            raise DockerError("")
        with (FAKE / "migrations").open("a") as file:
            file.write(f"{container.release}\n")

    def config(self, args: list[str]) -> None:
        """Check the files, or print the mark of a service (``--hash NAME``)."""
        if args == ["--quiet"]:
            for name in self.blocks():
                self.service_text(name)
            return
        text = self.service_text(args[1])
        out(f"{args[1]} {sha256(text.encode()).hexdigest()}")

    def stop(self, args: list[str]) -> None:
        """Stop services."""
        for name in (a for a in args if not a.startswith("-")):
            if container := service(self.name, name):
                container.stop()

    def rm(self, args: list[str]) -> None:
        """Stop and remove services."""
        self.stop(args)
        for name in (a for a in args if not a.startswith("-")):
            if container := service(self.name, name):
                container.remove()


def _nested(lines: list[str]) -> str:
    """Return the lines nested below the first one."""
    indent = len(lines[0]) - len(lines[0].lstrip())
    text = ""
    for line in lines[1:]:
        if len(line) - len(line.lstrip()) <= indent:
            break
        text += line + "\n"
    return text


def _value(text: str, key: str) -> str:
    match = re.search(rf"^\s+{re.escape(key)}: (.+)$", text, re.MULTILINE)
    return match.group(1).split(" #")[0].strip() if match else ""


def _items(text: str, key: str) -> list[str]:
    match = re.search(rf"^ +{key}:\n((?: +- .+\n)+)", text, re.MULTILINE)
    return re.findall(r"- (\S+)", match.group(1)) if match else []


def _published(text: str) -> dict[str, str]:
    """Return the ports of a service with the addresses of the host that lead there."""
    ports: dict[str, str] = {}
    for block in re.findall(r"^    ports:\n((?: +- .+\n)+)", text, re.MULTILINE):
        for item in re.findall(r"- (\S+)", block):
            mapping, _, protocol = item.partition("/")
            outside, _, inside = mapping.rpartition(":")
            if ":" not in outside:
                outside = f"0.0.0.0:{outside}"
            address, _, host = outside.rpartition(":")
            pairs = zip(_port_range(host), _port_range(inside), strict=True)
            for outer, inner in pairs:
                ports[f"{inner}/{protocol or 'tcp'}"] = f"{address}:{outer}"
    return ports


def _port_range(text: str) -> range:
    first, _, last = text.partition("-")
    return range(int(first), int(last or first) + 1)


def _section(text: str, name: str) -> list[str]:
    match = re.search(rf"^{name}:\n((?:[ #].*\n?)*)", text, re.MULTILINE)
    return re.findall(r"^  [\w-]+:.*$", match.group(1), re.MULTILINE) if match else []


def read_env(file: Path) -> dict[str, str]:
    """Read an ``.env`` file the way Compose does."""
    values: dict[str, str] = {}
    for line in file.read_text().splitlines() if file.exists() else []:
        if match := re.match(r"\s*(?:export\s+)?(\w+)\s*[=:]\s*(.*)", line):
            quoted = re.match(r"([\"'])(.*?)\1(?:\s+#.*)?\s*$", match.group(2))
            plain = re.sub(r"(^|\s+)#.*", "", match.group(2)).rstrip()
            values[match.group(1)] = quoted.group(2) if quoted else plain
    return values


def read_project(options: dict[str, list[str]]) -> Project:
    """Find the files and values of a Compose command from its options."""
    directory = Path(options.get("--project-directory", [str(Path.cwd())])[0])
    file = Path(options.get("--env-file", [str(directory / ".env")])[0])
    if "--env-file" in options and not file.exists():
        raise DockerError(f"couldn't find env file: {file}")
    env = {**read_env(file), **os.environ}
    names = options.get("--file") or env.get("COMPOSE_FILE", "compose.yml").split(":")
    files = [Path(name) if name[0] == "/" else directory / name for name in names]
    for path in files:
        if not path.exists():
            raise DockerError(f"open {path}: no such file or directory")
    match = re.search(r"^name: (\S+)", files[0].read_text(), re.MULTILINE)
    name = options.get("--project-name", [match.group(1) if match else ""])[0]
    project = Project(name, directory, files)
    project.env = env
    project.profiles = env.get("COMPOSE_PROFILES", "").split(",")
    project.profiles += options.get("--profile", [])
    return project


def compose(args: list[str]) -> None:
    """Run ``docker compose``."""
    options: dict[str, list[str]] = {}
    while args and args[0].startswith("--"):
        options.setdefault(args[0], []).append(args[1])
        args = args[2:]
    project = read_project(options)
    command, rest = args[0], args[1:]
    note("calls", f"compose[{project.name}] {' '.join(args)}")
    if fails(f"compose-{command}", project.name):
        raise DockerError(f"compose {command} failed")
    commands = {
        "up": project.up,
        "run": project.run,
        "config": project.config,
        "stop": project.stop,
        "rm": project.rm,
    }
    if command not in commands:
        raise DockerError(f"unexpected compose {command}", 2)
    lost = [c.name for c in lost_containers() if c.project == project.name]
    if lost and command != "config":
        raise DockerError(f"Error response from daemon: No such container: {lost[0]}")
    commands[command](rest)
