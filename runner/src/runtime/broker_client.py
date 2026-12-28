"""The runner's side of the guest broker: one client per managed process.

``guest_broker`` holds a process inside the guest and serves it over a socket.
A :class:`BrokerClient` stays attached to it: it connects again after every lost
connection, continues at the byte it had received, and hands over its input
exactly once.

Protocol (major version 1)
--------------------------
Frames in both directions: 4 bytes header length, 4 bytes payload length (big
endian), a JSON header and the payload. A header is a flat object of integers,
booleans, null and strings without escapes, commas and colons; ``op`` names the
operation. Within a major version both sides only add keys and operations:
unknown keys are ignored, unknown operations answered with ``error``. A runner
drives the brokers of every older version of its major.

What the client sends:

``hello {v}``                    answered with ``hello {v, pid}``
``attach {stdout, stderr}``      become the only receiver, from these positions
                                 on (null: the oldest output there is)
``ack {stdout, stderr}``         forget output before these positions;
                                 ``exit: true`` also confirms the exit code: the
                                 broker ends; ``forget: true`` also removes
                                 every record of the process
``write {seq}`` + payload        input; numbered from 1 without gaps, together
``eof {seq}``                    with its end; a number seen before has no effect
``resize {cols, rows}``          of a terminal
``status``                       answered with ``status``
``terminate {forget}``           end the process and its group (terminals: HUP,
                                 others: TERM, then KILL); answered with
                                 ``terminated`` once nothing of them is left

What the broker sends:

``attached {stdout, stderr, seq, exit}``  where the output continues, and the
                                 last input it accepted
``output {stream, position}`` + payload
``written {seq, queued, closed}`` everything up to ``seq`` is accepted; sent again
                                 once the process has read all of it
``exit {code}``                  after all output; 128 + n: ended by signal n
``error {code}``                 ``frame`` (the connection ends), ``operation``,
                                 ``detached``, ``replaced`` (by another client),
                                 ``gap`` or ``full`` (input ``seq`` is refused),
                                 ``resize``
"""

from __future__ import annotations

import asyncio
import json
import struct
from collections import deque
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from typing import Protocol

import structlog

from .json_values import is_dict
from .managed_process import (
    OUTPUT_LIMIT,
    OutputPositions,
    ProcessGoneError,
    ProcessOutput,
    ProcessState,
    guest_number,
)

logger = structlog.get_logger(__name__)

VERSION = 1
_LENGTHS = struct.Struct("!II")
#: Longest frame a broker may send.
_MAX_HEADER = 64 * 1024
_MAX_PAYLOAD = 1024 * 1024
#: Longest piece of input per frame, and input that may wait here.
WRITE_SIZE = 1024 * 1024
_WAITING_LIMIT = 4 * 1024 * 1024
#: Output that may wait here for its reader. Brokers hold no more than their
#: limit until it is confirmed; terminals and hostile guests just go on.
_UNREAD_LIMIT = OUTPUT_LIMIT + 1024 * 1024
_TERMINAL_UNREAD_LIMIT = 256 * 1024
#: What a piece of output costs here besides its bytes.
_PIECE_OVERHEAD = 1024
#: Confirmed output is reported after this many bytes or seconds.
_ACK_BYTES = 256 * 1024
_ACK_DELAY = 0.1
#: Seconds until a broker must have answered an attach.
_ATTACH_TIMEOUT = 15.0
#: Pauses between two attempts to connect again; each is twice as long.
_FIRST_RETRY = 0.5
_LONGEST_RETRY = 10.0
#: Seconds a broker gets to end after its result was confirmed.
_RELEASE_TIMEOUT = 2.0

Header = dict[object, object]


class BrokerConnection(Protocol):
    """A connection to a broker's socket. Failures are ``OSError``."""

    def write(self, data: bytes) -> None:
        """Send bytes, in the order of the calls."""
        ...

    async def read(self) -> bytes:
        """Return received bytes, none once the connection is over."""
        ...

    def close(self) -> None:
        """Close the connection and drop what is not sent."""
        ...


#: Connects to the broker: ``ProcessGoneError`` once there is none to connect to,
#: ``OSError`` when another attempt may succeed.
Connect = Callable[[], Awaitable[BrokerConnection]]


def encode_frame(header: dict[str, int | str | None], payload: bytes = b"") -> bytes:
    """Encode one frame."""
    encoded = json.dumps(header).encode("ascii")
    return _LENGTHS.pack(len(encoded), len(payload)) + encoded + payload


class FrameDecoder:
    """Split received bytes into frames."""

    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, data: bytes) -> Iterator[tuple[Header, bytes]]:
        """Yield the frames that *data* completes."""
        self._buffer += data
        while len(self._buffer) >= _LENGTHS.size:
            header, payload = _LENGTHS.unpack_from(self._buffer)
            if header > _MAX_HEADER or payload > _MAX_PAYLOAD:
                raise ConnectionError("The broker sent too large a frame")
            start = _LENGTHS.size + header
            if len(self._buffer) < start + payload:
                return
            frame = _decode_header(bytes(self._buffer[_LENGTHS.size : start]))
            data = bytes(self._buffer[start : start + payload])
            del self._buffer[: start + payload]
            yield frame, data


def _decode_header(raw: bytes) -> Header:
    try:
        header: object = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise ConnectionError("The broker sent an invalid header") from exc
    if not is_dict(header):
        raise ConnectionError("The broker sent an invalid header")
    return header


def _number(header: Header, name: str) -> int:
    value = guest_number(header.get(name))
    if value is None:
        raise ConnectionError(f"The broker sent no {name}")
    return value


@dataclass
class _Piece:
    """Output without a gap, from this position on."""

    position: int
    data: bytearray = field(default_factory=bytearray)


@dataclass
class _Output:
    """An output stream: what was received and not yet read."""

    #: The next expected byte.
    position: int | None
    #: Received output is joined: however small a guest cuts it, it costs its size.
    pieces: deque[_Piece] = field(default_factory=deque[_Piece])
    #: Memory the pieces take.
    unread: int = 0
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    #: Confirmed by the reader, and told to the broker.
    confirmed: int = 0
    reported: int = 0

    def receive(self, position: int, data: bytes) -> None:
        """Keep new output; bytes that came before are dropped."""
        expected = self.position or 0
        start = max(expected, position)
        fresh = data[start - position :]
        if not fresh:
            return
        if not self.pieces or start != expected:
            self.pieces.append(_Piece(start))
            self.unread += _PIECE_OVERHEAD
        self.pieces[-1].data += fresh
        self.unread += len(fresh)
        self.position = start + len(fresh)
        self.changed.set()

    def take(self, size: int) -> ProcessOutput:
        """Return up to *size* bytes of the oldest output."""
        piece = self.pieces[0]
        taken = ProcessOutput(piece.position, bytes(piece.data[:size]))
        del piece.data[:size]
        piece.position += len(taken.data)
        self.unread -= len(taken.data)
        if not piece.data:
            self.pieces.popleft()
            self.unread -= _PIECE_OVERHEAD
        return taken


@dataclass
class _Input:
    """One piece of input (None: its end) until the broker accepted it."""

    sequence: int
    data: bytes | None
    #: Resolved with None, or with why it can no longer be accepted.
    accepted: asyncio.Future[ProcessState | None]


@dataclass(frozen=True)
class BrokerStatus:
    """What a broker reports about its process."""

    #: Positions of the oldest and after the newest byte it holds.
    stdout: tuple[int, int]
    stderr: tuple[int, int]
    sequence: int
    queued: int
    exit_code: int | None


class BrokerClient:
    """Follow one managed process across lost connections.

    Attached until :meth:`detach`, :meth:`release` or :meth:`terminate`, or until
    :attr:`state` tells why there is nothing to follow any more.
    """

    def __init__(
        self,
        connect: Connect,
        positions: OutputPositions | None = None,
        *,
        terminal: bool = False,
        label: str = "",
    ) -> None:
        positions = positions or OutputPositions()
        #: Names the process in logs.
        self._label = label
        self._connect = connect
        self._terminal = terminal
        self._outputs = {
            "stdout": _Output(positions.stdout),
            "stderr": _Output(positions.stderr),
        }
        self._connection: BrokerConnection | None = None
        self._decoder = FrameDecoder()
        self._attached = False
        self._follower: asyncio.Task[None] | None = None
        self._state: ProcessState | None = None
        self._finished = asyncio.Event()
        self._read_some = asyncio.Event()
        self._accepted = 0
        self._inputs: list[_Input] = []
        self._in_flight = False
        self._termination: bytes | None = None
        self._terminated = asyncio.Event()
        self._questions: list[asyncio.Future[BrokerStatus]] = []
        self._ack_timer: asyncio.TimerHandle | None = None

    @property
    def state(self) -> ProcessState | None:
        """How following ended; None while the process is followed."""
        return self._state

    @property
    def accepted(self) -> int:
        """The number of the last input the broker accepted."""
        return self._accepted

    def position(self, stream: str) -> int:
        """Return the position of the next byte a reader of *stream* gets."""
        output = self._output(stream)
        return output.pieces[0].position if output.pieces else output.position or 0

    # --- Connection ---------------------------------------------------------------

    async def attach(self) -> None:
        """Attach for the first time; later losses are repaired by themselves.

        Raises:
            ProcessGoneError: The process ended and nobody serves it any more.
            OSError: The guest is not reachable for now.
        """
        await self._open()
        self._follower = asyncio.create_task(self._follow(), name="broker-client")

    async def detach(self) -> None:
        """Leave the process alone; its broker keeps it and its output."""
        self._finish(ProcessState("detached"))
        follower, self._follower = self._follower, None
        if follower is not None:
            follower.cancel()
            await asyncio.gather(follower, return_exceptions=True)
        self._drop_connection()

    async def _open(self) -> None:
        """Connect and attach where the received output ends."""
        connection = await self._connect()
        self._drop_connection()
        self._connection = connection
        self._decoder = FrameDecoder()
        try:
            await asyncio.wait_for(self._handshake(), _ATTACH_TIMEOUT)
        except asyncio.TimeoutError as exc:
            self._drop_connection()
            raise ConnectionError("The broker did not answer") from exc
        except BaseException:
            self._drop_connection()
            raise

    async def _handshake(self) -> None:
        self._send(encode_frame({"op": "hello", "v": VERSION}))
        positions = {name: output.position for name, output in self._outputs.items()}
        self._send(encode_frame({"op": "attach", **positions}))
        while not self._attached:
            if not await self._receive():
                raise ConnectionError("The broker closed the connection")

    def _drop_connection(self) -> None:
        connection, self._connection = self._connection, None
        self._attached = False
        self._in_flight = False
        if self._ack_timer is not None:
            self._ack_timer.cancel()
            self._ack_timer = None
        if connection is not None:
            connection.close()

    def _send(self, frame: bytes) -> None:
        """Send a frame; a lost connection shows on its receiving side."""
        connection = self._connection
        if connection is not None:
            try:
                connection.write(frame)
            except OSError:
                logger.debug("broker_write_failed", process=self._label, exc_info=True)
                connection.close()

    async def _receive(self) -> bool:
        """Handle what arrives next; False once the connection is over."""
        connection = self._connection
        if connection is None:
            return False
        data = await connection.read()
        for header, payload in self._decoder.feed(data):
            self._handle(header, payload)
        return bool(data)

    async def _follow(self) -> None:
        """Receive until the end, connecting again whenever that is needed."""
        loop = asyncio.get_running_loop()
        pause = _FIRST_RETRY
        try:
            while True:
                connected_at = loop.time()
                await self._receive_all()
                self._drop_connection()
                if self._state is not None or self._terminated.is_set():
                    return
                if loop.time() - connected_at >= _LONGEST_RETRY:
                    pause = _FIRST_RETRY
                while not await self._reopen(pause):
                    pause = min(2 * pause, _LONGEST_RETRY)
        except ProcessGoneError as gone:
            self._finish(gone.state)
        finally:
            self._drop_connection()
            self._finish(
                ProcessState("closed" if self._terminated.is_set() else "lost")
            )

    async def _receive_all(self) -> None:
        """Handle frames until the connection is over; wait for slow readers."""
        try:
            while await self._receive():
                while self._is_full() and self._waits_for_readers():
                    self._read_some.clear()
                    await self._read_some.wait()
        except OSError as exc:
            logger.info(
                "broker_connection_lost",
                process=self._label,
                error_type=type(exc).__name__,
            )
        except Exception:
            logger.exception("broker_connection_failed", process=self._label)

    async def _reopen(self, pause: float) -> bool:
        """Attach again after *pause*; False if that failed for now.

        Only the guest itself or the hypervisor tells that a process is gone.
        """
        await asyncio.sleep(pause)
        try:
            await self._open()
        except ProcessGoneError:
            raise
        except OSError:
            logger.debug("broker_unreachable", process=self._label, exc_info=True)
            return False
        except Exception:
            logger.exception("broker_attach_failed", process=self._label)
            return False
        logger.info("broker_attached_again", process=self._label)
        return True

    def _is_full(self) -> bool:
        """Whether as much output waits here as may wait."""
        limit = _TERMINAL_UNREAD_LIMIT if self._terminal else _UNREAD_LIMIT
        return sum(output.unread for output in self._outputs.values()) >= limit

    def _waits_for_readers(self) -> bool:
        """Whether output is due: that of a process that has to end is dropped."""
        return self._termination is None and self._state is None

    def _finish(self, state: ProcessState) -> None:
        """Record why there is nothing to follow any more and wake everybody."""
        if self._state is not None:
            return
        self._state = state
        self._finished.set()
        self._read_some.set()
        for output in self._outputs.values():
            output.changed.set()
        for entry in self._inputs:
            if not entry.accepted.done():
                entry.accepted.set_result(state)
        self._inputs.clear()
        for question in self._questions:
            if not question.done():
                question.set_exception(ProcessGoneError(state))
        self._questions.clear()

    # --- Frames -------------------------------------------------------------------

    def _handle(self, header: Header, payload: bytes) -> None:
        """Handle one frame; operations of newer brokers are ignored."""
        operation = header.get("op")
        if operation == "output":
            output = self._outputs.get(str(header.get("stream")))
            if output is None:
                raise ConnectionError("The broker sent output for an unknown stream")
            if self._waits_for_readers() or not self._is_full():
                output.receive(_number(header, "position"), payload)
        elif operation == "attached":
            self._continue(header)
        elif operation == "written":
            self._accept(_number(header, "seq"))
        elif operation == "exit":
            self._end(header.get("code"))
        elif operation == "terminated":
            self._terminated.set()
        elif operation == "status":
            self._answer(header)
        elif operation == "error":
            self._refuse(header.get("code"))

    def _continue(self, header: Header) -> None:
        """Take up an attachment: repeat what the broker may have missed."""
        for name, output in self._outputs.items():
            position = _number(header, name)
            output.reported = 0
            if output.position is None or position > output.position:
                output.position = position
        self._attached = True
        self._accept(_number(header, "seq"))
        self._report()
        if self._questions:
            self._send(encode_frame({"op": "status"}))
        if self._termination is not None:
            self._send(self._termination)

    def _end(self, code: object) -> None:
        stdout, stderr = (each.position for each in self._outputs.values())
        self._finish(ProcessState("ended", guest_number(code), stdout, stderr))

    def _refuse(self, code: object) -> None:
        """Handle an ``error`` of the broker."""
        if code == "replaced":
            self._finish(ProcessState("replaced"))
        elif code == "full":
            self._in_flight = False
        elif code != "detached":
            logger.warning(
                "broker_refused_request", process=self._label, code=str(code)[:64]
            )

    # --- Output -------------------------------------------------------------------

    def _output(self, stream: str) -> _Output:
        output = self._outputs.get(stream)
        if output is None:
            raise ValueError(f"unknown stream: {stream!r}")
        return output

    async def output(self, stream: str, size: int) -> ProcessOutput:
        """Wait for output of one stream and return up to *size* bytes of it.

        An empty piece means its end; :attr:`state` tells whether that is the
        end of the process. Only one reader per stream.
        """
        output = self._output(stream)
        while not output.pieces:
            if self._state is not None:
                return ProcessOutput(output.position or 0, b"")
            output.changed.clear()
            await output.changed.wait()
        chunk = output.take(size)
        self._read_some.set()
        return chunk

    def acknowledge(self, stream: str, position: int) -> None:
        """Let the guest forget output of *stream* before *position*."""
        output = self._output(stream)
        output.confirmed = max(output.confirmed, position)
        if self._terminal or not self._attached:
            return
        if output.confirmed - output.reported >= _ACK_BYTES:
            self._report()
        elif self._ack_timer is None and output.confirmed > output.reported:
            loop = asyncio.get_running_loop()
            self._ack_timer = loop.call_later(_ACK_DELAY, self._report)

    def _report(self) -> None:
        """Tell the broker how much output is confirmed."""
        if self._ack_timer is not None:
            self._ack_timer.cancel()
            self._ack_timer = None
        if any(each.confirmed > each.reported for each in self._outputs.values()):
            self._send(encode_frame({"op": "ack", **self._confirmed()}))

    def _confirmed(self) -> dict[str, int | str | None]:
        """Return the confirmed positions, which count as reported now."""
        for output in self._outputs.values():
            output.reported = output.confirmed
        return {name: output.confirmed for name, output in self._outputs.items()}

    # --- Input --------------------------------------------------------------------

    async def write(self, data: bytes, sequence: int | None = None) -> None:
        """Hand input to the process; returns once the guest holds it.

        A process that does not read delays that only when 4 MiB wait for it.
        *sequence* numbers the input (from 1, its end included): the same number
        is applied once, whoever repeats it. Without it this client counts.
        Cancelling the caller does not take the input back.

        Raises:
            ProcessGoneError: The process ended or cannot be reached any more.
            BufferError: Too much input waits already.
        """
        if len(data) > WRITE_SIZE:
            raise ValueError("The input is too long for one piece")
        await self._hand_over(data, sequence)

    async def write_eof(self, sequence: int | None = None) -> None:
        """Close the process's input after everything written so far."""
        await self._hand_over(None, sequence)

    async def _hand_over(self, data: bytes | None, sequence: int | None) -> None:
        if sequence is None:
            last = self._inputs[-1].sequence if self._inputs else self._accepted
            sequence = last + 1
        if sequence <= self._accepted:
            return
        if self._state is not None:
            raise ProcessGoneError(self._state)
        entry = self._queue(data, sequence)
        self._send_input()
        refusal = await asyncio.shield(entry.accepted)
        if refusal is not None:
            raise ProcessGoneError(refusal)

    def _queue(self, data: bytes | None, sequence: int) -> _Input:
        """Return the waiting input of this number, in the order of the numbers."""
        for entry in self._inputs:
            if entry.sequence == sequence:
                return entry
        waiting = sum(len(entry.data or b"") for entry in self._inputs)
        if data and waiting + len(data) > _WAITING_LIMIT:
            raise BufferError("The process does not read its input")
        accepted = asyncio.get_running_loop().create_future()
        entry = _Input(sequence, data, accepted)
        self._inputs.append(entry)
        self._inputs.sort(key=lambda each: each.sequence)
        return entry

    def _send_input(self) -> None:
        """Send the next piece of input once the one before it is accepted."""
        if not self._attached or self._in_flight or not self._inputs:
            return
        entry = self._inputs[0]
        if entry.sequence != self._accepted + 1:
            return
        self._in_flight = True
        operation = "eof" if entry.data is None else "write"
        header = {"op": operation, "seq": entry.sequence}
        self._send(encode_frame({**header}, entry.data or b""))

    def _accept(self, sequence: int) -> None:
        """Release accepted input and go on with the next.

        Also how a refused piece is sent again: the broker reports its last
        accepted input once more when the process has read everything.
        """
        self._accepted = max(self._accepted, sequence)
        while self._inputs and self._inputs[0].sequence <= self._accepted:
            entry = self._inputs.pop(0)
            self._in_flight = False
            if not entry.accepted.done():
                entry.accepted.set_result(None)
        self._send_input()

    # --- Control ------------------------------------------------------------------

    def resize(self, cols: int, rows: int) -> None:
        """Change the size of the terminal."""
        self._send(encode_frame({"op": "resize", "cols": cols, "rows": rows}))

    async def status(self) -> BrokerStatus:
        """Ask the broker what it holds."""
        if self._state is not None:
            raise ProcessGoneError(self._state)
        question: asyncio.Future[BrokerStatus] = (
            asyncio.get_running_loop().create_future()
        )
        self._questions.append(question)
        if self._attached:
            self._send(encode_frame({"op": "status"}))
        return await question

    def _answer(self, header: Header) -> None:
        status = BrokerStatus(
            stdout=(_number(header, "stdout_start"), _number(header, "stdout")),
            stderr=(_number(header, "stderr_start"), _number(header, "stderr")),
            sequence=_number(header, "seq"),
            queued=_number(header, "queued"),
            exit_code=guest_number(header.get("exit")),
        )
        for question in self._questions:
            if not question.done():
                question.set_result(status)
        self._questions.clear()

    async def wait(self) -> int | None:
        """Wait for the end and return the exit code, None if it is unknown."""
        await self._finished.wait()
        return None if self._state is None else self._state.code

    async def release(self, *, forget: bool = False) -> None:
        """Let the broker end: the result of the ended process was taken.

        A broker that does not hear it ends 15 minutes later by itself.
        *forget* also removes the records that refuse a second start.
        """
        if self._state is not None and self._state.status == "ended":
            header = {"op": "ack", "exit": True, "forget": forget}
            self._send(encode_frame({**header, **self._confirmed()}))
            if self._follower is not None:
                await asyncio.wait({self._follower}, timeout=_RELEASE_TIMEOUT)
        await self.detach()

    async def terminate(self, *, forget: bool = False) -> None:
        """End the process and its group; returns once the guest proved that.

        Callers bound the time: a guest that cannot be reached is asked again
        and again. *forget* as for :meth:`release`.

        Raises:
            ProcessGoneError: The end is not proven; a close has to find out.
        """
        if self._state is None:
            self._termination = encode_frame({"op": "terminate", "forget": forget})
            self._read_some.set()
            if self._attached:
                self._send(self._termination)
            if self._follower is not None:
                await asyncio.wait({self._follower})
        proven = self._terminated.is_set()
        state = self._state or ProcessState("lost")
        ended = ("ended", "gone", "absent") if forget else ("ended", "gone")
        if not proven and state.status not in ended:
            raise ProcessGoneError(state)
        await self.release(forget=forget)
