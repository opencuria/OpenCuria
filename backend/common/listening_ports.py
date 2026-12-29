"""Find the TCP ports workspace background processes listen on.

Background processes start in their own session (``setsid``): the session id
of every descendant equals the process's pid. A descendant that starts a
session of its own (some dev servers do) is still found through its parent
chain. One command lists listening sockets with their owners (``ss``) and
every process's parent and session (``ps``); pure parsing keeps the decision
testable.

Only ports of processes OpenCuria started (and their descendants) are app
ports: OpenCuria's own services in the workspace (the desktop, the browser's
debug port) and anything else listening stay out of reach of web previews.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field

from common.workspace_browser import CDP_PORT

_SEPARATOR = "--opencuria-sessions--"

#: Run inside the workspace (as root, so ``ss`` sees every owner).
LISTENING_COMMAND = [
    "sh",
    "-c",
    f"ss -Hltnp 2>/dev/null; echo {_SEPARATOR}; ps -e -o pid=,ppid=,sid= 2>/dev/null",
]

_PID = re.compile(r"pid=(\d+)")
#: OpenCuria's own loopback services that no gateway ever forwards to, even
#: when a process OpenCuria started launched them: the shared browser's
#: DevTools would hand out its logged-in sessions.
RESERVED_PORTS = frozenset({CDP_PORT})


@dataclass(frozen=True)
class ListeningSnapshot:
    """Listening TCP ports in a workspace, seen from one process session."""

    #: Whether a process of the session still exists (``None``: unknown).
    alive: bool | None
    #: Ports the session (and its descendants) listens on, ascending.
    owned: tuple[int, ...]
    #: Every listening TCP port in the workspace.
    ports: frozenset[int]
    #: App ports: each port of a process OpenCuria started (or a descendant),
    #: mapped to that process's pid.
    apps: Mapping[int, int] = field(default_factory=dict[int, int])

    def port_for(self, requested: int | None) -> int | None:
        """Return the port to forward to: *requested*, or the lowest one.

        An explicit port only has to be listening (it may belong to a child
        such as a container proxy); without one the process's own lowest
        port is used, so debug or HMR side ports do not win.
        """
        if requested is not None:
            return requested if requested in self.ports else None
        return self.owned[0] if self.owned else None


def _local_port(address: str) -> int | None:
    port = address.rsplit(":", 1)[-1]
    return int(port) if port.isdigit() and 0 < int(port) <= 65535 else None


@dataclass(frozen=True)
class _Process:
    parent: int
    session: int


def _processes(text: str) -> dict[int, _Process]:
    """Parse ``ps -e -o pid=,ppid=,sid=`` (older probes print no ppid)."""
    processes: dict[int, _Process] = {}
    for line in text.splitlines():
        fields = line.split()
        if not 2 <= len(fields) <= 3 or not all(f.isdigit() for f in fields):
            continue
        pid, *rest = (int(value) for value in fields)
        parent, session = (rest[0], rest[1]) if len(rest) == 2 else (0, rest[0])
        processes[pid] = _Process(parent, session)
    return processes


def _root_of(
    pid: int, processes: Mapping[int, _Process], roots: Collection[int]
) -> int | None:
    """Return the root (one of *roots*) *pid* descends from, else None.

    A process belongs to a root when it is in the root's session or one of
    its ancestors is (or is the root itself).
    """
    seen: set[int] = set()
    current = pid
    while current not in seen and current > 0:
        seen.add(current)
        info = processes.get(current)
        if current in roots:
            return current
        if info is None:
            return None
        if info.session in roots:
            return info.session
        current = info.parent
    return None


def _sockets(text: str) -> Iterable[tuple[int, set[int]]]:
    """Yield each listening port with the pids that own its socket."""
    for line in text.splitlines():
        fields = line.split()
        # State Recv-Q Send-Q Local:Port Peer:Port [users:((...))]
        if len(fields) < 5 or fields[0] != "LISTEN":
            continue
        port = _local_port(fields[3])
        if port is not None and port not in RESERVED_PORTS:
            yield port, {int(pid) for pid in _PID.findall(" ".join(fields[5:]))}


def parse_listening(
    output: str, session_id: int | None, apps: Collection[int] = ()
) -> ListeningSnapshot:
    """Parse :data:`LISTENING_COMMAND` output for the session *session_id*.

    *apps* are the pids of every running process OpenCuria started in the
    workspace; their ports (and their descendants') become the app ports.
    Without a session only the app ports count.
    """
    sockets, _, table = output.partition(_SEPARATOR)
    processes = _processes(table)
    roots: set[int] = {session_id} if session_id else set()
    owned: set[int] = set()
    ports: set[int] = set()
    app_ports: dict[int, int] = {}
    app_roots = set(apps) | roots
    for port, owners in _sockets(sockets):
        ports.add(port)
        for owner in sorted(owners):
            if _root_of(owner, processes, roots) is not None:
                owned.add(port)
            root = _root_of(owner, processes, app_roots)
            if root is not None:
                app_ports.setdefault(port, root)
    alive = (
        any(_root_of(pid, processes, roots) is not None for pid in processes)
        if processes and roots
        else None
    )
    return ListeningSnapshot(
        alive=alive,
        owned=tuple(sorted(owned)),
        ports=frozenset(ports),
        apps=dict(sorted(app_ports.items())),
    )


# -- Which port serves the app's pages --------------------------------------

#: What the gateway asks each candidate port when a process listens on several.
PAGE_PROBE = (
    b"GET / HTTP/1.1\r\nHost: localhost:%d\r\nAccept: text/html,*/*;q=0.8\r\n"
    b"User-Agent: OpenCuria-preview-probe\r\nConnection: close\r\n\r\n"
)
#: How much of an answer the probe reads (its head is enough).
PAGE_PROBE_LIMIT = 16 * 1024
_STATUS = re.compile(rb"^HTTP/\d(?:\.\d)? (\d{3})")
_HTML = (b"text/html", b"application/xhtml+xml")
#: The worst score: the port did not answer HTTP.
NO_PAGE = 4


def page_score(head: bytes) -> int:
    """Rank a port by its answer to :data:`PAGE_PROBE`; lower is a better page.

    0: a page (2xx HTML); 1: a redirect (often to a login page); 2: an HTML
    error page (an API's 404 in debug mode); 3: another HTTP answer (JSON,
    a WebSocket-only or HMR port); :data:`NO_PAGE`: no HTTP at all.
    """
    match = _STATUS.match(head)
    if match is None:
        return NO_PAGE
    status = int(match[1])
    lines = head.split(b"\r\n\r\n", 1)[0].lower().split(b"\r\n")
    content_type = next(
        (
            line.split(b":", 1)[1].strip()
            for line in lines
            if line.startswith(b"content-type:")
        ),
        b"",
    )
    html = content_type.startswith(_HTML)
    if 200 <= status < 300 and html:
        return 0
    if 300 <= status < 400:
        return 1
    return 2 if html else 3


def page_port(scores: Mapping[int, int]) -> int | None:
    """Return the port that serves pages best (the lowest among equals)."""
    if not scores:
        return None
    return min(scores, key=lambda port: (scores[port], port))
