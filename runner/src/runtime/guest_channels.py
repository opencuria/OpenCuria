"""The ends of a guest broker: its frames, its clients and the process's streams.

A part of the program ``guest_broker``, whose limits on imports and on Python
versions hold here, too. ``broker_client`` describes the frames.
"""

from __future__ import annotations

import os

TYPE_CHECKING = False
if TYPE_CHECKING:
    #: A flat JSON value (booleans are integers) and a frame header.
    Scalar = int | str | None
    Header = dict[str, Scalar]

#: Bytes moved by one read, write or output frame.
CHUNK = 64 * 1024
#: Input accepted ahead of a process that does not read it.
INPUT_LIMIT = 4 * 1024 * 1024
#: Longest frame a client may send (a header, and one write of the runner).
MAX_HEADER = 4 * 1024
MAX_PAYLOAD = 2 * 1024 * 1024
#: What an ended process may have left in a pipe (Linux: 1 MiB at most). More
#: than that comes from programs it left behind, whose output is not its own.
PIPE_CAPACITY = 1024 * 1024
#: Seconds without progress after which a client no longer slows a terminal.
STALLED = 10

_VALUES = {"true": True, "false": False, "null": None}
_WORDS = {"None": "null", "True": "true", "False": "false"}


def _scalar(text: str) -> Scalar:
    if text[:1] == '"':
        return text.strip('"')
    return _VALUES[text] if text in _VALUES else int(text)


def decode_header(raw: bytes) -> Header:
    """Decode a header; ``ValueError`` for what is none."""
    text = raw.decode("ascii").strip()
    if text[:1] + text[-1:] != "{}":
        raise ValueError("not an object")
    members = [member.partition(":") for member in text[1:-1].split(",")]
    return {name.strip(' "'): _scalar(value.strip()) for name, _, value in members}


def encode_header(header: Header) -> str:
    """Encode a header of values this program made itself."""
    members: list[str] = []
    for name, value in header.items():
        text = f'"{value}"' if isinstance(value, str) else str(value)
        members.append(f'"{name}": {_WORDS.get(text, text)}')
    return "{" + ", ".join(members) + "}"


def encode_frame(header: Header, payload: bytes = b"") -> bytes:
    """Encode one frame."""
    raw = encode_header(header).encode("ascii")
    return b"".join(
        (len(raw).to_bytes(4, "big"), len(payload).to_bytes(4, "big"), raw, payload)
    )


def position_of(value: object) -> int | None:
    """Return a stream position of a header, None if it names none."""
    return value if type(value) is int and value >= 0 else None


def push(descriptor: int, buffer: bytearray) -> bool:
    """Write as much of *buffer* as fits; False once nobody reads it."""
    while buffer:
        try:
            written = os.write(descriptor, memoryview(buffer)[:CHUNK])
        except BlockingIOError:
            return True
        except OSError:
            return False
        del buffer[:written]
    return True


def pull(descriptor: int) -> bytes | None:
    """Read what is there (None: nothing yet, empty: nothing will follow)."""
    try:
        return os.read(descriptor, CHUNK)
    except BlockingIOError:
        return None
    except OSError:
        # Also how a terminal reports that its last program ended.
        return b""


class Stream:
    """An output stream of the process: its kept bytes and their positions."""

    def __init__(self, name: str, descriptor: int, ring: int) -> None:
        self.name = name
        self.descriptor = descriptor
        self.ring = ring
        self.data = bytearray()
        self.start = 0
        self.sent = 0
        #: Bytes still read once the process ended.
        self.rest = PIPE_CAPACITY

    @property
    def end(self) -> int:
        """The position after the last byte."""
        return self.start + len(self.data)

    def feed(self, data: bytes) -> None:
        """Keep output of the process; a ring drops what became too old."""
        self.data += data
        if self.ring:
            self._drop(self.end - self.ring)

    def acknowledge(self, position: int) -> None:
        """Forget output its receiver has; a ring keeps it for the next one."""
        if not self.ring:
            self._drop(min(position, self.end))

    def seek(self, position: int | None) -> None:
        """Send from *position* on, or as close to it as there is output."""
        wanted = self.start if position is None else position
        self.sent = max(self.start, min(wanted, self.end))

    def take(self) -> tuple[int, bytes]:
        """Return the next output to send and its position."""
        position = self.sent
        first = position - self.start
        data = bytes(self.data[first : first + CHUNK])
        self.sent += len(data)
        return position, data

    def close(self) -> None:
        """Stop reading: the process and its output ended."""
        if self.descriptor >= 0:
            os.close(self.descriptor)
            self.descriptor = -1

    def _drop(self, position: int) -> None:
        if position > self.start:
            del self.data[: position - self.start]
            self.start = position
            self.sent = max(self.sent, position)


class Client:
    """A connection of a runner and its buffers."""

    def __init__(self, descriptor: int, now: float) -> None:
        os.set_blocking(descriptor, False)
        self.descriptor = descriptor
        self.inbox = bytearray()
        self.outbox = bytearray()
        self.moved = now
        self.exit_sent = False
        self.ending = False

    def send(self, operation: str, payload: bytes = b"", **fields: Scalar) -> None:
        """Queue a frame."""
        self.outbox += encode_frame({"op": operation, **fields}, payload)

    @property
    def stalls_at(self) -> float:
        """When nobody waits any more for a client that takes nothing until then."""
        return self.moved + STALLED

    def stalled(self, now: float) -> bool:
        """Whether the runner took nothing for so long that nobody waits for it."""
        return bool(self.outbox) and now >= self.stalls_at

    def flush(self, now: float) -> bool:
        """Send what the connection takes; False once it is over."""
        pending = len(self.outbox)
        alive = push(self.descriptor, self.outbox)
        if len(self.outbox) < pending or not pending:
            self.moved = now
        return alive and not self.ending

    def frame(self) -> tuple[bytes, bytes] | None:
        """Take the next complete frame: its header and payload."""
        if len(self.inbox) < 8:
            return None
        header = int.from_bytes(self.inbox[:4], "big")
        payload = int.from_bytes(self.inbox[4:8], "big")
        if header > MAX_HEADER or payload > MAX_PAYLOAD:
            raise ValueError("frame is too large")
        end = 8 + header + payload
        if len(self.inbox) < end:
            return None
        frame = bytes(self.inbox[8 : 8 + header]), bytes(self.inbox[8 + header : end])
        del self.inbox[:end]
        return frame


class Input:
    """What the process still has to read, applied once and in order."""

    def __init__(self, descriptor: int) -> None:
        self.descriptor = descriptor
        self.queue = bytearray()
        self.sequence = 0
        self.ended = descriptor < 0

    @property
    def closed(self) -> bool:
        """Whether the process takes no more input."""
        return self.descriptor < 0

    def accept(self, sequence: int, data: bytes | None) -> str | None:
        """Apply input (None: its end) once; return why it was refused."""
        if sequence <= self.sequence:
            return None
        if sequence != self.sequence + 1:
            return "gap"
        if data is not None and len(self.queue) + len(data) > INPUT_LIMIT:
            return "full"
        self.sequence = sequence
        if data is None:
            self.ended = True
        elif not self.ended:
            self.queue += data
        self.flush()
        return None

    def flush(self) -> None:
        """Write what the process takes; close its input after the last byte."""
        alive = self.closed or push(self.descriptor, self.queue)
        if not alive or (self.ended and not self.queue):
            self.close()

    def close(self) -> None:
        """Take no more input."""
        self.queue.clear()
        self.ended = True
        if self.descriptor >= 0:
            os.close(self.descriptor)
            self.descriptor = -1
