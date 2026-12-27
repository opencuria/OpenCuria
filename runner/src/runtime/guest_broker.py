"""Guest program that holds one managed process and serves it over a socket.

``guest_launcher`` forks it for every managed process, command and terminal;
the runner drives it through ``<control directory>/socket``. It outlives the
SSH connection and the runner that started it, keeps output until the runner
confirms it and applies every input exactly once.

``broker_client`` describes the protocol. Within a major version this side may
only add keys and operations too: a runner also drives brokers that another
version of it started.

It stays resident once per process, so it imports only modules that Python
has built in or loads for a few kilobytes: no ``json``, ``signal``, ``socket``.
It runs on Python 3.8 and newer, on Linux and in MSYS2.
"""

from __future__ import annotations

import _signal
import _socket
import fcntl
import os
import select
import sys
import time

from .guest_channels import (
    CHUNK,
    Client,
    Input,
    Stream,
    decode_header,
    encode_header,
    position_of,
    pull,
)

TYPE_CHECKING = False
if TYPE_CHECKING:
    from .guest_channels import Header

VERSION = 1
#: Terminal output kept for a client that attaches again.
TERMINAL_RING = 256 * 1024
MAX_CLIENTS = 8
#: Seconds an ended process waits for a client before its result is dropped.
LINGER = 15 * 60
#: Seconds a process runs without a client before it is ended. The runner stays
#: attached to all it knows, and gave this one up long ago if it was only away.
UNATTENDED = 60 * 60
#: Pauses between looks for the rest of an ended process's group.
FIRST_LOOK = 0.05
LAST_LOOK = 1.0
#: Seconds between TERM (a terminal: HUP) and KILL.
TERM_GRACE = 0.2
HANGUP_GRACE = 2.0


class _Listener(_socket.socket):
    """The listening socket; the C type accepts plain descriptors."""

    if TYPE_CHECKING:

        def _accept(self) -> tuple[int, object]: ...

    def take(self) -> int:
        """Accept a connection and return its descriptor."""
        return self._accept()[0]


def _write_file(name: str, text: str) -> bool:
    """Replace a file of the control directory; False when the disk is full."""
    try:
        with open(name + ".tmp", "w", encoding="utf-8") as file:
            file.write(text)
        os.replace(name + ".tmp", name)
    except OSError:
        return False
    return True


def _stat(pid: int) -> list[str] | None:
    """Return the fields of ``/proc/<pid>/stat`` from the state on."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as file:
            return file.read().rsplit(")", 1)[1].split()
    except (FileNotFoundError, ProcessLookupError):
        return None


def _group() -> list[int]:
    """Return the living others of this process's group."""
    own, group = os.getpid(), str(os.getpgid(0))
    members: list[int] = []
    for name in os.listdir("/proc"):
        fields = _stat(int(name)) if name.isdigit() else None
        if fields and fields[2] == group and fields[0] != "Z" and int(name) != own:
            members.append(int(name))
    return members


def _remove(home: str) -> int | None:
    """Start to remove the isolated home; return the process that does it."""
    try:
        return os.posix_spawn("/bin/rm", ["rm", "-rf", "--", home], {}, setpgroup=0)
    except OSError:
        # The close that follows an isolated process removes it.
        return None


def _take_name() -> None:
    """Be no ``python``: a guest that ends all of those must not end this one."""
    try:
        with open("/proc/self/comm", "w", encoding="ascii") as file:
            file.write("opencuria")
    except OSError:
        # Only Linux lets a process choose its name.
        return


def _kill(target: int, number: int) -> None:
    """Signal a process or group; whether it ended is looked up afterwards."""
    try:
        os.kill(target, number)
    except OSError:
        return


class _Process:
    """The process, its group and the way to their end."""

    def __init__(self, pid: int, *, whole_group: bool, terminal: bool) -> None:
        self.pid = pid
        self.code: int | None = None
        #: The process ended, and its group where the exit stands for that too.
        self.ended = False
        #: Removes what the ended process leaves on the disk.
        self.cleaner: int | None = None
        self._whole_group = whole_group
        self._terminal = terminal
        self._look_at = 0.0
        self._pause = FIRST_LOOK
        self._killing = False
        self._kill_at: float | None = None

    @property
    def ending(self) -> bool:
        """Whether it ended or was asked to."""
        return self.ended or self._killing or self._kill_at is not None

    def reap(self) -> None:
        """Collect the exit code once the process ended."""
        while True:
            try:
                pid, status = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return
            if pid == 0:
                return
            self.cleaner = None if pid == self.cleaner else self.cleaner
            if pid == self.pid:
                number = os.WTERMSIG(status)
                self.code = 128 + number if number else os.WEXITSTATUS(status)

    def terminate(self, now: float) -> None:
        """Ask the process and its group to end; :meth:`advance` insists."""
        if self.ending:
            return
        self._whole_group = True
        self._signal(_signal.SIGHUP if self._terminal else _signal.SIGTERM)
        self._kill_at = now + (HANGUP_GRACE if self._terminal else TERM_GRACE)

    def advance(self, now: float) -> None:
        """Look whether everything ended; kill what outlived its grace."""
        if self.ended:
            return
        if self._kill_at is not None and now >= self._kill_at:
            self._kill_at = None
            self._killing = True
            self._signal(_signal.SIGKILL)
            self._pause = FIRST_LOOK
        if self.code is not None and now >= self._look_at:
            self.ended = not self._others_live()
            self._kill_at = None if self.ended else self._kill_at
            self._look_at = now + self._pause
            self._pause = min(2 * self._pause, LAST_LOOK)

    def next_look(self) -> float | None:
        """Return when :meth:`advance` has something to do."""
        look = None if self.code is None or self.ended else self._look_at
        moments = [each for each in (self._kill_at, look) if each is not None]
        return min(moments, default=None)

    def _others_live(self) -> bool:
        """Whether the rest of the group lives on; what a KILL missed gets it."""
        if self._terminal or not self._whole_group:
            return False
        members = _group()
        if members and self._killing:
            self._signal(_signal.SIGKILL)
        return bool(members)

    def _signal(self, number: int) -> None:
        """Signal the group: a terminal's process leads its own, others ours."""
        if self._terminal:
            targets = [-self.pid] if self.code is None else []
        else:
            targets = _group()
        for target in targets:
            _kill(target, number)


class Broker:
    """Move bytes between the process and the attached client until it is over."""

    def __init__(self, settings: dict[str, int], identity: str, home: str) -> None:
        terminal = settings["resize"] > 0
        ring = TERMINAL_RING if terminal else 0
        self._settings = settings
        self._identity = identity
        self._home = home
        self._limit = settings["buffer"]
        self._streams = {
            name: Stream(name, settings[name], ring) for name in ("stdout", "stderr")
        }
        self._input = Input(settings["stdin"])
        self._process = _Process(
            settings["child"], whole_group=settings["group"] > 0, terminal=terminal
        )
        self._listener = _Listener(_socket.AF_UNIX, _socket.SOCK_STREAM)
        self._wake, self._waker = os.pipe()
        self._clients: list[Client] = []
        self._attached: Client | None = None
        self._idle_since = time.monotonic()
        self._linger = LINGER
        self._published = False
        self._confirmed = False
        self._forget = False
        self._waiting: list[Client] = []

    def open(self) -> str | None:
        """Claim the control directory; return why it was refused, if it was.

        The lock orders this against a close: after its tombstone nothing
        starts, before it the close finds the identity.
        """
        ends = [self._settings[name] for name in ("stdin", "stdout", "stderr")]
        for descriptor in (self._wake, self._waker, self._listener.fileno(), *ends):
            if descriptor >= 0:
                os.set_blocking(descriptor, False)
        for number in (_signal.SIGCHLD, _signal.SIGTERM):
            _signal.signal(number, lambda _number, _frame: None)
        _signal.set_wakeup_fd(self._waker, warn_on_full_buffer=False)
        lock = self._lock()
        if os.path.exists("closed"):
            return "closed"
        if os.path.exists("identity"):
            return "exists"
        if os.path.lexists("socket"):
            os.unlink("socket")
        self._listener.bind("socket")
        os.chmod("socket", 0o600)
        self._listener.listen(MAX_CLIENTS)
        if not _write_file("identity", self._describe()):
            return "disk"
        os.close(lock)
        return None

    def run(self) -> None:
        """Serve until the result is confirmed, dropped or not needed."""
        now = time.monotonic()
        while not self._over(now):
            ready, writable, _ = select.select(
                self._readers(now), self._writers(), [], self._timeout(now)
            )
            now = time.monotonic()
            self._turn(ready, writable, now)

    def finish(self) -> None:
        """Remove the socket and end, never while a close signals the group."""
        self._lock()
        names = ["socket"]
        if self._forget:
            names += ["identity", "exit", "closed", "lock"]
        for name in names:
            if os.path.lexists(name):
                os.unlink(name)
        if self._forget:
            directory = os.getcwd()
            os.chdir("/")
            os.rmdir(directory)

    @staticmethod
    def _lock() -> int:
        """Wait for the control directory's lock; closing it releases it."""
        lock = os.open("lock", os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        return lock

    def _describe(self) -> str:
        """Return the identity a close compares before it signals anybody."""
        own, child = _stat(os.getpid()), _stat(self._process.pid)
        if own is None or child is None:
            raise RuntimeError("/proc is not available")
        members: Header = {"broker": VERSION, "pid": os.getpid(), "starttime": own[19]}
        members.update(pgid=int(own[2]), sid=int(own[3]))
        members.update(child=self._process.pid, child_starttime=child[19])
        members["terminal"] = self._settings["resize"] > 0
        return f"{encode_header(members)[:-1]}, {self._identity[1:]}"

    def _over(self, now: float) -> bool:
        return self._published and (self._confirmed or now >= self._left_at())

    def _left_at(self) -> float:
        """Return when nobody comes any more unless somebody comes until then."""
        if self._attached is not None:
            return float("inf")
        return self._idle_since + (self._linger if self._published else UNATTENDED)

    def _readers(self, now: float) -> list[int]:
        """Everything that may be read: output only while there is room."""
        streams = [each for each in self._streams.values() if each.descriptor >= 0]
        wanted = [each.descriptor for each in streams if self._has_room(each, now)]
        clients = [client.descriptor for client in self._clients]
        return [self._listener.fileno(), self._wake, *clients, *wanted]

    def _writers(self) -> list[int]:
        writers = [client.descriptor for client in self._clients if client.outbox]
        if self._input.queue:
            writers.append(self._input.descriptor)
        return writers

    def _timeout(self, now: float) -> float | None:
        """Sleep until the next thing to do; without one until something comes."""
        moments: list[float] = []
        look = self._process.next_look()
        if look is not None:
            moments.append(look)
        if self._attached is None and (self._published or not self._process.ending):
            moments.append(self._left_at())
        client = self._attached
        if client is not None and client.outbox and not client.stalled(now):
            moments.append(client.stalls_at)
        return max(0.0, min(moments) - now) if moments else None

    def _turn(self, ready: list[int], writable: list[int], now: float) -> None:
        """Do what the descriptors and the clock ask for."""
        if self._wake in ready:
            if _signal.SIGTERM in os.read(self._wake, CHUNK):
                # The guest shuts down, which must not wait for a client.
                self._linger = 0
            self._process.reap()
        for stream in self._streams.values():
            if stream.descriptor in ready:
                self._read(stream)
        if self._input.descriptor in writable:
            self._input.flush()
            if not self._input.queue:
                self._report_input(self._attached)
        for client in list(self._clients):
            if client.descriptor in ready:
                self._serve(client, now)
        if self._listener.fileno() in ready:
            self._accept(now)
        self._process.advance(now)
        self._settle(now)
        self._send(now)

    def _has_room(self, stream: Stream, now: float) -> bool:
        """Whether more output fits; a terminal waits only for a live client."""
        if stream.ring:
            client = self._attached
            waits = client is not None and not client.stalled(now)
            return not waits or stream.end - stream.sent <= stream.ring - CHUNK
        kept = sum(len(each.data) for each in self._streams.values())
        return kept < self._limit or len(stream.data) < CHUNK

    def _read(self, stream: Stream) -> bool:
        """Take output once; whether there may be more."""
        data = pull(stream.descriptor)
        if data:
            stream.feed(data)
        elif data is not None:
            stream.close()
        return bool(data)

    def _settle(self, now: float) -> None:
        """Publish the exit code once all output is read and the home is gone."""
        if self._published:
            return
        if not self._process.ended:
            if now >= self._left_at():
                self._process.terminate(now)
            return
        if not all(self._drained(stream, now) for stream in self._streams.values()):
            return
        if self._home:
            self._process.cleaner, self._home = _remove(self._home), ""
        if self._process.cleaner is not None:
            return
        self._input.close()
        result: Header = {name: each.end for name, each in self._streams.items()}
        result["code"] = self._process.code
        _write_file("exit", encode_header(result))
        self._published = True
        self._idle_since = now
        self._answer_terminations()

    def _drained(self, stream: Stream, now: float) -> bool:
        """Read the last output of the ended process, now also beyond the limit."""
        while stream.descriptor >= 0:
            if stream.ring and not self._has_room(stream, now):
                return False
            before = stream.end
            more = self._read(stream)
            stream.rest -= stream.end - before
            if not more or stream.rest <= 0:
                stream.close()
        return True

    def _send(self, now: float) -> None:
        """Hand all clients what there is for them; drop those that are gone."""
        for client in list(self._clients):
            if not self._hand_over(client, now):
                self._drop(client, now)

    def _hand_over(self, client: Client, now: float) -> bool:
        """Send until the connection is full or nothing is left; False: it is over.

        Nothing else may end this: only a full connection wakes the loop again.
        """
        while client.flush(now):
            if client.outbox or client is not self._attached or not self._offer(client):
                return True
        return False

    def _offer(self, client: Client) -> bool:
        """Queue output of each stream, after all of it the exit code."""
        for stream in self._streams.values():
            position, data = stream.take()
            if data:
                client.send("output", data, stream=stream.name, position=position)
        if not client.outbox and self._published and not client.exit_sent:
            client.exit_sent = True
            client.send("exit", code=self._process.code)
        return bool(client.outbox)

    def _accept(self, now: float) -> None:
        try:
            descriptor = self._listener.take()
        except OSError:
            return
        if len(self._clients) < MAX_CLIENTS:
            self._clients.append(Client(descriptor, now))
        else:
            os.close(descriptor)

    def _drop(self, client: Client, now: float) -> None:
        """Forget a connection; the process never notices."""
        self._clients.remove(client)
        os.close(client.descriptor)
        if client in self._waiting:
            self._waiting.remove(client)
        if client is self._attached:
            self._attached = None
            self._idle_since = now

    def _serve(self, client: Client, now: float) -> None:
        """Handle the frames a client sent."""
        data = pull(client.descriptor)
        if data == b"":
            return self._drop(client, now)
        client.inbox += data or b""
        try:
            while (frame := client.frame()) is not None:
                self._handle(client, frame, now)
        except ValueError:
            client.send("error", code="frame")
            client.ending = True

    def _handle(self, client: Client, frame: tuple[bytes, bytes], now: float) -> None:
        """Answer one request; what needs the attachment is refused without it."""
        header = decode_header(frame[0])
        operation = header.get("op")
        if operation == "hello":
            client.send("hello", v=VERSION, pid=os.getpid())
        elif operation == "attach":
            self._attach(client, header, now)
        elif operation == "status":
            self._status(client)
        elif operation == "terminate":
            self._forget = self._forget or header.get("forget") is True
            self._terminate(client, now)
        elif operation not in ("ack", "write", "eof", "resize"):
            client.send("error", code="operation")
        elif client is not self._attached:
            client.send("error", code="detached")
        elif operation == "ack":
            self._acknowledge(header)
        elif operation == "resize":
            self._resize(client, header)
        else:
            self._apply_input(client, header, frame[1])

    def _attach(self, client: Client, header: Header, now: float) -> None:
        """Make *client* the only one that receives output and sends input."""
        previous = self._attached
        if previous is not None and previous is not client:
            previous.send("error", code="replaced")
            previous.ending = True
        self._attached = client
        client.moved = now
        client.exit_sent = False
        for name, stream in self._streams.items():
            stream.seek(position_of(header.get(name)))
        client.send(
            "attached",
            stdout=self._streams["stdout"].sent,
            stderr=self._streams["stderr"].sent,
            seq=self._input.sequence,
            exit=self._process.code if self._published else None,
        )

    def _acknowledge(self, header: Header) -> None:
        for name, stream in self._streams.items():
            position = position_of(header.get(name))
            if position is not None:
                stream.acknowledge(position)
        self._forget = self._forget or header.get("forget") is True
        if self._published and (self._forget or header.get("exit") is True):
            self._confirmed = True

    def _apply_input(self, client: Client, header: Header, payload: bytes) -> None:
        sequence = position_of(header.get("seq"))
        if sequence is None:
            raise ValueError("input without a number")
        data = payload if header["op"] == "write" else None
        refusal = self._input.accept(sequence, data)
        if refusal is None:
            self._report_input(client)
        else:
            client.send("error", code=refusal, seq=sequence)

    def _report_input(self, client: Client | None) -> None:
        """Tell what input is applied and how much of it still waits."""
        if client is not None:
            client.send(
                "written",
                seq=self._input.sequence,
                queued=len(self._input.queue),
                closed=self._input.closed,
            )

    def _resize(self, client: Client, header: Header) -> None:
        stdout = self._streams["stdout"].descriptor
        size = [position_of(header.get(name)) or 0 for name in ("rows", "cols")]
        if self._settings["resize"] <= 0 or not all(0 < each < 65536 for each in size):
            client.send("error", code="resize")
        elif stdout >= 0:
            packed = b"".join(each.to_bytes(2, sys.byteorder) for each in (*size, 0, 0))
            fcntl.ioctl(stdout, self._settings["resize"], packed)

    def _status(self, client: Client) -> None:
        stdout, stderr = self._streams["stdout"], self._streams["stderr"]
        client.send(
            "status",
            stdout=stdout.end,
            stdout_start=stdout.start,
            stderr=stderr.end,
            stderr_start=stderr.start,
            seq=self._input.sequence,
            queued=len(self._input.queue),
            attached=self._attached is not None,
            exit=self._process.code if self._published else None,
        )

    def _terminate(self, client: Client, now: float) -> None:
        """End the process as a close does, and let nothing start here again."""
        self._waiting.append(client)
        if self._published:
            self._answer_terminations()
            return
        _write_file("closed", "true")
        self._process.terminate(now)

    def _answer_terminations(self) -> None:
        """Report the end; whoever asked for it needs no result any more."""
        self._confirmed = self._forget or bool(self._waiting) or self._confirmed
        for client in self._waiting:
            client.send("terminated")
        self._waiting.clear()


def main(arguments: list[str]) -> int:
    """Hold the process the launcher forked, over descriptors it opened."""
    directory, identity, home = arguments[:3]
    _take_name()
    names = [item.partition("=") for item in arguments[3:]]
    settings = {name: int(value) for name, _, value in names}
    os.chdir(directory)
    broker = Broker(settings, identity, home)
    refusal = broker.open()
    os.write(settings["status"], (refusal or "+").encode("ascii"))
    if refusal is not None:
        return 125
    os.write(settings["go"], b"g")
    os.close(settings["go"])
    os.close(settings["status"])
    broker.run()
    broker.finish()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
