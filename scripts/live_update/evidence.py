"""The logs of every part in one directory, for whoever has to explain a failure."""

from __future__ import annotations

import re
import shutil
import subprocess
import threading
from collections.abc import Iterable
from pathlib import Path

from live_update.tools import ask, start

#: Settings whose value is a secret.
_SECRET = re.compile(
    r"^[A-Z0-9_]*(?:KEY|SECRET|TOKEN|PASSWORD|_URL|DSN)[A-Z0-9_]*=(.+)$"
)
#: Shorter values are words that other lines hold, too.
_SECRET_SIZE = 16
_HIDDEN = "(a secret)"


def secrets_of(settings: str) -> set[str]:
    """Return the values of an ``.env`` that nobody may read in a log."""
    found: set[str] = set()
    for line in settings.splitlines():
        match = _SECRET.match(line)
        value = match[1].strip("'\"") if match else ""
        # The password in an address counts, the address does not.
        value = value.rpartition("@")[0].rpartition(":")[2] if "://" in value else value
        if len(value) >= _SECRET_SIZE:
            found.add(value)
    return found


def redact(folder: Path, secrets: Iterable[str]) -> None:
    """Take *secrets* out of every file below *folder*."""
    known = [secret.encode() for secret in secrets if secret]
    for path in folder.rglob("*"):
        if path.is_file():
            content = path.read_bytes()
            for secret in known:
                content = content.replace(secret, _HIDDEN.encode())
            path.write_bytes(content)


class Recorder:
    """Writes down what every container says, those included that are removed later."""

    def __init__(self, logs: Path) -> None:
        self._folder = logs / "containers"
        self._folder.mkdir(parents=True)
        self._known: dict[str, subprocess.Popen[bytes]] = {}
        self._over = threading.Event()
        self._thread = threading.Thread(target=self._watch, daemon=True)

    def open(self) -> None:
        """Record from now on."""
        self._thread.start()

    def _watch(self) -> None:
        while not self._over.wait(1):
            shown = ["docker", "ps", "--no-trunc", "--format", "{{.ID}} {{.Names}}"]
            for line in ask(shown, fails=True).splitlines():
                container, _, name = line.partition(" ")
                if name.startswith("opencuria") and self._ended(container):
                    log = self._folder / f"{name}-{container[:8]}.log"
                    since = ["--since", "1s"] if container in self._known else []
                    follow = ["docker", "logs", "--follow", "--timestamps", *since]
                    self._known[container] = start([*follow, container], log)

    def _ended(self, container: str) -> bool:
        """Whether nobody records the container: it is new, or was started again."""
        known = self._known.get(container)
        return known is None or known.poll() is not None

    def close(self) -> None:
        """Stop recording."""
        self._over.set()
        if self._thread.is_alive():
            self._thread.join()
        for process in self._known.values():
            process.kill()
            process.wait()


def collect(logs: Path, installation: Path, runner: str) -> None:
    """Add what the installer and the runner wrote, and how the machine looks."""
    for name in ("log", "last.json", "journal.json"):
        source = installation / "update" / name
        if source.is_dir():
            shutil.copytree(source, logs / "installer", dirs_exist_ok=True)
        elif source.exists():
            shutil.copy(source, logs / name)
    questions = {
        "runner.log": ["journalctl", "--no-pager", "--output", "cat", "--unit", runner],
        "docker.txt": ["docker", "ps", "--all"],
        "units.txt": ["systemctl", "list-units", "--no-pager", "--all", "opencuria*"],
        "machines.txt": ["virsh", "list", "--all"],
        "firewall.txt": ["iptables-save"],
        "memory.txt": ["free", "--mebi"],
        "disk.txt": ["df", "--human-readable"],
    }
    for name, argv in questions.items():
        if shutil.which(argv[0]):
            (logs / name).write_text(ask(argv, fails=True) + "\n", encoding="utf-8")
    known: set[str] = set()
    for path in installation.rglob(".env"):
        known |= secrets_of(path.read_text(encoding="utf-8"))
    redact(logs, known)
    for path in [logs, *logs.rglob("*")]:
        # CI uploads them as another user.
        path.chmod(0o755 if path.is_dir() else 0o644)
