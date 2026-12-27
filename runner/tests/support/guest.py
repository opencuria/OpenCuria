"""The guest's side of managed processes, run on this host.

``LocalGuest`` calls the launcher inside the test process and lets the broker run
as a fork of it, so that both are measured and can be given faults. What a guest
really runs, separate interpreters started by the commands of
``managed_process``, is :func:`start_process` and :func:`run_program`.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import fcntl
import functools
import io
import json
import os
import signal
import socket
import tempfile
import warnings
from collections.abc import Callable, Generator
from pathlib import Path
from typing import NamedTuple, NoReturn
from unittest import mock

import coverage

from src.runtime import guest_broker, guest_launcher, guest_relay
from src.runtime.agent_env import ISOLATED_AGENT_CONFIG_ROOT
from src.runtime.broker_client import BrokerClient
from src.runtime.managed_process import (
    BROKER,
    OutputPositions,
    ProcessGoneError,
    ProcessLaunch,
    ProcessState,
    broker_socket,
    managed_argv,
    managed_close_argv,
    managed_input,
    managed_status_argv,
)
from tests.support.waiting import wait_until

#: Seconds a test waits for one answer of a broker.
PATIENCE = 10.0
#: What marks the launcher of an isolated process.
ISOLATED = {"OPENCURIA_ISOLATED_AGENT": "1"}


def current_token() -> dict[str, str]:
    """Return this host's boot identity as the guest token probe would."""
    return guest_launcher.guest_token()


@contextlib.contextmanager
def short_directory() -> Generator[Path]:
    """Yield a directory whose name leaves room for the path of a socket."""
    with tempfile.TemporaryDirectory(prefix="oc-") as directory:
        yield Path(directory)


def is_running(pid: int) -> bool:
    """Whether a process runs (a zombie does not)."""
    found = guest_launcher.process_stat(pid)
    return found is not None and found["state"] != "Z"


# --- Launcher and broker in this process ----------------------------------------------


def _save_coverage() -> None:
    """Keep what a fork measured before it ends or runs another program."""
    running = coverage.Coverage.current()
    if running is not None:
        running.stop()
        running.save()


_replace_process = guest_launcher._replace_process


def _continue_as(program: str, command: list[str], environment: dict[str, str]) -> None:
    """Stand in for the launcher's exec: a broker goes on as this very fork."""
    if guest_launcher._LOAD not in command:
        _save_coverage()
        _replace_process(program, command, environment)
    arguments = command[command.index(guest_launcher._LOAD) + 1 :]
    settings = dict(argument.split("=") for argument in arguments[3:])
    # Only what an exec keeps stays open, and nobody sends a program in vain.
    os.set_inheritable(int(settings["program"]), False)
    with open(int(settings["program"]), "rb", closefd=False) as sent:
        sent.read()
    for descriptor in [int(name) for name in os.listdir("/proc/self/fd")]:
        with contextlib.suppress(OSError):
            if fcntl.fcntl(descriptor, fcntl.F_GETFD) & fcntl.FD_CLOEXEC:
                os.close(descriptor)
    code = guest_broker.main(arguments)
    _save_coverage()
    os._exit(code)


def documents(*values: object) -> bytes:
    """Return the launcher's input with these documents."""
    encoded = [json.dumps(value).encode() for value in values]
    return b"".join(len(each).to_bytes(4, "big") + each for each in encoded)


class Reply(NamedTuple):
    """What the launcher answered: its exit code and what it printed."""

    code: int
    answer: dict[str, object]


def refusal(code: str, reason: str = "") -> Reply:
    """Return the launcher's answer to a start that it refuses or that fails."""
    answer: dict[str, object] = {"ok": False, "code": code}
    if reason:
        answer["reason"] = reason
    return Reply(guest_launcher.REFUSED, answer)


class LocalGuest:
    """A guest whose launcher and brokers are this process and forks of it."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.token = current_token()
        self._forks: list[int] = []

    def launcher(self, *arguments: str, stdin: bytes = b"") -> Reply:
        """Run the launcher with these arguments and this standard input."""
        output = io.StringIO()
        umask = os.umask(0o022)
        with (
            mock.patch.object(guest_launcher, "_replace_process", _continue_as),
            mock.patch("os.fork", functools.partial(self._fork, os.fork)),
            mock.patch("sys.stdin", io.TextIOWrapper(io.BytesIO(stdin))),
            contextlib.redirect_stdout(output),
            warnings.catch_warnings(),
        ):
            # Forks of a process with threads: these only run the guest programs.
            warnings.simplefilter("ignore", DeprecationWarning)
            code = guest_launcher.main(list(arguments))
        os.umask(umask)
        text = output.getvalue()
        return Reply(code, json.loads(text) if text else {})

    def control(self, name: str = "process") -> Path:
        """Return the control directory of a process."""
        return self.root / name

    def request(
        self,
        launch: ProcessLaunch,
        *,
        config_root: str = ISOLATED_AGENT_CONFIG_ROOT,
        environment: dict[str, str] | None = None,
        tamper: Callable[[dict[str, dict[str, object]]], None] | None = None,
    ) -> Reply:
        """Start *launch* as the runner does.

        *environment* and *tamper* (with the configuration) are what the runner
        would never send: the guest has to refuse it by itself.
        """
        launch = dataclasses.replace(
            launch, expected_token=launch.expected_token or self.token
        )
        argv = managed_argv(launch, config_root=config_root)
        document = managed_input(launch, config_root=config_root)
        config = json.loads(argv[-1])
        if tamper is not None:
            tamper(config)
        if environment is not None:
            document = documents(environment, launch.command, BROKER)
        directory, action = argv[argv.index("-c") + 2 : -1]
        with mock.patch.dict(os.environ, ISOLATED if argv[0] == "env" else {}):
            return self.launcher(directory, action, json.dumps(config), stdin=document)

    def start(self, command: list[str], name: str = "process", **launch) -> Path:
        """Start a process and return its control directory."""
        control = self.control(name)
        reply = self.request(
            ProcessLaunch(command, control_path=str(control), **launch)
        )
        assert reply == Reply(0, {"ok": True})
        return control

    def close(self, control: Path) -> int:
        """End a process with the launcher and return its exit code."""
        return self.launcher(str(control), "close").code

    def state(self, control: Path) -> ProcessState:
        """Return what the launcher knows about a process."""
        return ProcessState.parse(json.dumps(self.launcher(str(control), "status")[1]))

    def close_all(self) -> None:
        """End what the test left running."""
        for control in self.root.iterdir():
            if (control / "identity").exists():
                self.close(control)

    def end(self) -> None:
        """End what the test left running and reap the brokers."""
        for control in self.root.iterdir():
            # A broker that ends by itself also keeps what was measured.
            with contextlib.suppress(OSError), RawClient(control) as client:
                client.send("terminate")
                client.ended()
        self.close_all()
        # Each of them still writes down what was measured.
        assert wait_until(self._all_reaped, timeout=30)

    def relay(self, control: Path, stdin: int, stdout: int) -> int:
        """Run the relay as a fork with these standard streams; return its pid."""

        def leave(code: int, leave: Callable[[int], NoReturn] = os._exit) -> NoReturn:
            _save_coverage()
            leave(code)

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            pid = os.fork()
        if pid == 0:
            os.dup2(stdin, 0)
            os.dup2(stdout, 1)
            os.closerange(3, 1024)
            with mock.patch("os._exit", leave):
                leave(guest_relay.main([broker_socket(str(control))]))
        self._forks.append(pid)
        return pid

    def _all_reaped(self) -> bool:
        self._forks = [
            pid for pid in self._forks if os.waitpid(pid, os.WNOHANG)[0] == 0
        ]
        return not self._forks

    def _fork(self, fork: Callable[[], int]) -> int:
        """Stand in for the launcher's fork: this process reaps its brokers."""
        pid = fork()
        if pid:
            self._forks.append(pid)
        return pid


def identity_of(control: Path) -> dict[str, object]:
    """Return the identity a broker recorded."""
    return json.loads((control / "identity").read_text())


def pid_of(control: Path, name: str = "pid") -> int:
    """Return the broker's process id, or the one of its process (``child``)."""
    pid = identity_of(control)[name]
    assert isinstance(pid, int)
    return pid


# --- A client that speaks the protocol byte by byte -----------------------------------


class Frame(NamedTuple):
    """A frame of a broker."""

    header: dict[str, object]
    payload: bytes


class RawClient:
    """A connection to a broker, without anything the runner's client adds."""

    def __init__(self, control: Path) -> None:
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.socket.settimeout(PATIENCE)
        try:
            self.socket.connect(broker_socket(str(control)))
        except OSError:
            self.socket.close()
            raise
        self._received = b""

    def __enter__(self) -> RawClient:
        """Return the client."""
        return self

    def __exit__(self, *_: object) -> None:
        """Close the connection."""
        self.socket.close()

    def send(self, operation: str, payload: bytes = b"", **fields: object) -> None:
        """Send one frame."""
        header = json.dumps({"op": operation, **fields}).encode()
        lengths = len(header).to_bytes(4, "big") + len(payload).to_bytes(4, "big")
        self.socket.sendall(lengths + header + payload)

    def _take(self, size: int) -> bytes:
        while len(self._received) < size:
            data = self.socket.recv(1024 * 1024)
            if not data:
                raise EOFError
            self._received += data
        taken, self._received = self._received[:size], self._received[size:]
        return taken

    def receive(self) -> Frame:
        """Return the next frame; ``EOFError`` once the broker hung up."""
        header, payload = self._take(4), self._take(4)
        document = json.loads(self._take(int.from_bytes(header, "big")))
        return Frame(document, self._take(int.from_bytes(payload, "big")))

    def receive_until(self, operation: str) -> list[Frame]:
        """Return the frames up to the first one of *operation*, included."""
        frames = [self.receive()]
        while frames[-1].header["op"] != operation:
            frames.append(self.receive())
        return frames

    def receive_text(self, ending: bytes) -> bytes:
        """Return the output up to *ending*, however it is cut into frames."""
        output = b""
        while not output.endswith(ending):
            output += self.receive_until("output")[-1].payload
        return output

    def attach(self, stdout: int | None = None, stderr: int | None = None) -> Frame:
        """Become the broker's client."""
        self.send("attach", stdout=stdout, stderr=stderr)
        return self.receive_until("attached")[-1]

    def ended(self) -> bool:
        """Whether the broker hung up; everything before that is dropped."""
        try:
            while True:
                self.receive()
        except (EOFError, ConnectionResetError):
            return True


def output_of(frames: list[Frame], stream: str = "stdout") -> bytes:
    """Return the output of *stream* in these frames; positions must fit."""
    output = b""
    start: int | None = None
    for header, payload in frames:
        if header["op"] == "output" and header["stream"] == stream:
            position = header["position"]
            assert isinstance(position, int)
            start = position if start is None else start
            assert position == start + len(output)
            output += payload
    return output


# --- The commands of the runner, run as separate interpreters -------------------------


async def run_program(argv: list[str], document: bytes = b"") -> tuple[int, str, str]:
    """Run a guest command locally; return its exit code, stdout and stderr."""
    process = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(document), 30)
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await process.wait()
        raise
    assert process.returncode is not None
    return process.returncode, stdout.decode(), stderr.decode()


async def start_process(
    launch: ProcessLaunch,
    *,
    config_root: str = ISOLATED_AGENT_CONFIG_ROOT,
    argv: list[str] | None = None,
    document: bytes | None = None,
) -> dict[str, object]:
    """Run the start command of *launch*; return the launcher's answer."""
    launch = dataclasses.replace(
        launch, expected_token=launch.expected_token or current_token()
    )
    code, stdout, stderr = await run_program(
        argv or managed_argv(launch, config_root=config_root),
        managed_input(launch, config_root=config_root)
        if document is None
        else document,
    )
    answer = json.loads(stdout or "null")
    assert isinstance(answer, dict), stderr
    assert (code == 0) is (answer["ok"] is True)
    return answer


async def process_state(control_path: str) -> ProcessState:
    """Return what the guest knows about a process."""
    code, stdout, stderr = await run_program(managed_status_argv(control_path))
    assert code == 0, stderr
    return ProcessState.parse(stdout)


async def close_process(control_path: str) -> int:
    """End a process with the launcher and return its exit code."""
    return (await run_program(managed_close_argv(control_path)))[0]


class LocalConnection:
    """A connection to a broker's socket without SSH in between."""

    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self._reader = reader
        self._writer = writer

    def write(self, data: bytes) -> None:
        """Send bytes."""
        self._writer.write(data)

    async def read(self) -> bytes:
        """Return received bytes, none once the connection is over."""
        return await self._reader.read(64 * 1024)

    def close(self) -> None:
        """Close the connection and drop what is not sent."""
        self._writer.transport.abort()


async def connect_broker(control_path: str) -> LocalConnection:
    """Connect to a broker as ``BrokerClient`` expects it."""
    try:
        streams = await asyncio.open_unix_connection(broker_socket(control_path))
    except OSError:
        state = await process_state(control_path)
        if state.status != "running":
            raise ProcessGoneError(state) from None
        raise
    return LocalConnection(*streams)


async def attach_client(
    control_path: str,
    positions: OutputPositions | None = None,
    *,
    terminal: bool = False,
) -> BrokerClient:
    """Attach the runner's client to a broker."""
    client = BrokerClient(
        lambda: connect_broker(control_path), positions, terminal=terminal
    )
    await client.attach()
    return client


def kill(pid: int) -> None:
    """Kill a process and wait until it is gone."""
    os.kill(pid, signal.SIGKILL)
    assert wait_until(lambda: not is_running(pid))
