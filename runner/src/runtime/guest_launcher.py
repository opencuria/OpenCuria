"""Guest program that starts, closes and inspects managed processes.

It runs once per request, as ``python3 -c <this program> <control directory>
<action>``; it needs Python 3.8 and runs on Linux and in MSYS2.

``start <config>`` checks the launch, forks a broker (``guest_broker``) that
holds the process independently of this program's SSH session, waits until its
socket listens and the process runs, and prints ``{"ok": true}``; a refused
launch prints ``{"ok": false, "code": ...}``, a failed one with the ``reason``,
and exits 125. Standard input carries the environment, the command and the
broker's source, each as 4 bytes length (big endian) and JSON: secrets never
appear in an argv.
``close`` ends the process and fences the directory: afterwards nothing starts
there any more. Exit code 126 means that the end is not proven.
``status`` prints what is known about the process, without its broker.
``token`` prints the identity of this guest's boot.

The control directory has ``lock``, ``identity`` (of the broker), ``socket``,
``exit`` and the tombstone ``closed``, never a command, environment or output. It
has to last as long as the guest runs: a start names the boot it was meant for.
"""

from __future__ import annotations

import _signal
import fcntl
import json
import marshal
import os
import re
import select
import sys
import termios
import time
from contextlib import suppress
from importlib import import_module

from .guest_agent_env import (
    ISOLATED_AGENT_PATH,
    ISOLATED_ENV_LIMIT,
    WINDOWS,
    isolated_environment,
    remove_home,
    require,
    run,
    text_of,
)

TYPE_CHECKING = False
if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

#: Largest document of a launch.
LAUNCH_FRAME_LIMIT = 1024 * 1024

#: Exit codes of refused launches and of closes that prove nothing.
REFUSED = 125
UNPROVEN = 126
#: Seconds between TERM (a terminal: HUP) and KILL, and until giving up.
TERM_GRACE = 0.2
HANGUP_GRACE = 2.0
KILL_TIMEOUT = 5.0
#: Control directories of processes that ended before go after a day.
PRUNE_AGE = 24 * 60 * 60
PRUNE_INTERVAL = 60 * 60
#: Where guests keep the control directories, and where they did before 1.0.
CONTROL_ROOT = "/run/opencuria/streams"
FORMER_CONTROL_ROOT = "/var/lib/opencuria/streams"

#: Runs the broker's compiled program, which the launcher sends.
_LOAD = (
    "import marshal,sys;p=dict(a.split('=')for a in sys.argv[4:])['program'];"
    "exec(marshal.load(open(int(p),'rb')))"
)
#: Has glibc give the broker's large buffers back as soon as they are empty.
_FRUGAL = {f"MALLOC_{name}_THRESHOLD_": "1048576" for name in ("MMAP", "TRIM")}
#: The termios input flag of UTF-8 terminals (``termios.IUTF8`` is newer than
#: 3.8): without it, erasing a character leaves a part of it behind.
_IUTF8 = 0x20000 if WINDOWS else 0x4000
_CONTROL_DIRECTORY = re.compile(r"[0-9a-f]{64}")


class RefusedError(Exception):
    """The launch was refused; nothing of it runs."""

    def __init__(self, code: str, reason: str = "") -> None:
        super().__init__(code)
        self.code = code
        #: For people: what failed and why, never a value of the launch.
        self.reason = reason


def _explain(step: str, error: Exception) -> str:
    """Tell what failed; the message of the error may quote the launch."""
    why = error.strerror if isinstance(error, OSError) else None
    return f"{step}: {why or type(error).__name__}"


# --- Guest and processes ----------------------------------------------------------


def guest_token() -> dict[str, str]:
    """Return what identifies this boot: a reboot, reset or clone changes it.

    Linux: the kernel's boot id and the start time of init. Windows (MSYS2):
    the bootstrap's per-seed instance id and the kernel's boot counter.
    """
    try:
        boot = _read("/proc/sys/kernel/random/boot_id").strip()
        start = _read("/proc/1/stat").rsplit(")", 1)[1].split()[19]
    except FileNotFoundError:
        key = (
            "/proc/registry/HKEY_LOCAL_MACHINE/SYSTEM/CurrentControlSet/Control/"
            "Session Manager/Memory Management/PrefetchParameters/BootId"
        )
        with open(key, "rb") as file:
            count = int.from_bytes(file.read()[:4], "little")
        instance = _read("/c/ProgramData/opencuria/instance-id").strip()
        boot, start = f"windows-{instance[:64]}-{count}", str(count)
    return {"boot_id": boot, "init_starttime": start}


def _fork_count() -> int | None:
    """Return how many processes this boot made so far; None where nobody counts."""
    for line in _read("/proc/stat").splitlines():
        if line.startswith("processes "):
            return int(line.split()[1])
    return None


def _read(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as file:
        return file.read()


def process_stat(pid: int) -> dict[str, object] | None:
    """Return the state and identity of a process, None once it is gone."""
    try:
        fields = _read(f"/proc/{pid}/stat").rsplit(")", 1)[1].split()
    except (FileNotFoundError, ProcessLookupError):
        return None
    return {
        "state": fields[0],
        "pgid": int(fields[2]),
        "sid": int(fields[3]),
        "starttime": fields[19],
    }


def _members(pgid: object) -> list[int]:
    """Return the living members of a process group."""
    members: list[int] = []
    for name in os.listdir("/proc"):
        found = process_stat(int(name)) if name.isdigit() else None
        if found and found["pgid"] == pgid and found["state"] != "Z":
            members.append(int(name))
    return members


def _load(directory: str, name: str) -> dict[str, Any] | None:
    """Return a record of a control directory, None if it has none."""
    try:
        return json.loads(_read(f"{directory}/{name}"))
    except (FileNotFoundError, ValueError):
        # Files are replaced as a whole: only a crashed guest leaves a broken one.
        return None


def _lock(directory: str) -> int:
    """Wait for the lock that orders starts, ends and closes."""
    lock = os.open(f"{directory}/lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX)
    return lock


# --- Start ------------------------------------------------------------------------


def _answer(members: dict[str, object]) -> None:
    """Print one JSON object; this program's output is not buffered."""
    sys.stdout.write(json.dumps(members) + "\n")


def _read_document(limit: int) -> bytes:
    """Read one length-prefixed JSON document from standard input."""
    length = int.from_bytes(sys.stdin.buffer.read(4), "big")
    require(0 < length <= limit)
    document = sys.stdin.buffer.read(length)
    require(len(document) == length)
    return document


def _session_environment(kind: object, members: dict[str, object]) -> dict[str, str]:
    """Return this SSH session's environment with the launch's own on top."""
    environment = dict(os.environ)
    if kind != "stream":
        path = environment.get("PATH", ISOLATED_AGENT_PATH)
        environment["PATH"] = f"{environment.get('HOME', '')}/.local/bin:{path}"
    if kind == "terminal":
        environment["TERM"] = "xterm-256color"
        if WINDOWS:
            # Native console programs need a console behind the terminal.
            environment["MSYS"] = f"{environment.get('MSYS', '')} enable_pcon".strip()
    environment.update({name: text_of(value) for name, value in members.items()})
    return environment


class _Launch:
    """A process to start: its program, its surroundings and its identity."""

    def __init__(self, directory: str, config: dict[str, Any]) -> None:
        self.directory = directory
        self.config = config
        self.umask = os.umask(0o077)
        self.kind: object = config.get("kind")
        self.isolated: dict[str, object] = config.get("isolated_agent") or {}
        self.home = ""
        self.command: list[str] = []
        self.broker = ""
        self.environment: dict[str, str] = {}
        self.identity: dict[str, object] = dict(guest_token())

    def prepare(self) -> None:
        """Check the launch; an isolated process gets its home."""
        if self.config.get("expected_token") != self.identity:
            raise RefusedError("token")
        self.identity["forks"] = _fork_count()
        require(self.kind in ("stream", "command", "terminal"))
        limit = ISOLATED_ENV_LIMIT if self.isolated else LAUNCH_FRAME_LIMIT
        members: dict[str, object] = json.loads(_read_document(limit))
        self.command = json.loads(_read_document(LAUNCH_FRAME_LIMIT))
        self.broker = text_of(json.loads(_read_document(LAUNCH_FRAME_LIMIT)))
        require(type(members) is dict and type(self.command) is list)
        os.makedirs(self.directory, mode=0o700, exist_ok=True)
        for name, code in (("closed", "closed"), ("identity", "exists")):
            if os.path.exists(f"{self.directory}/{name}"):
                raise RefusedError(code)
        if self.isolated:
            self.home = text_of(self.isolated.get("home"))
            self.identity["isolated_home"] = self.home
            self.environment = isolated_environment(self.isolated, members)
        else:
            self.environment = _session_environment(self.kind, members)

    def number(self, name: str) -> int:
        """Return an integer of the configuration."""
        value = self.config.get(name)
        if not isinstance(value, int):
            raise RefusedError("config")
        return value


class _Streams:
    """The ends of the process's streams: its own and the broker's."""

    def __init__(self, launch: _Launch) -> None:
        self.terminal = launch.kind == "terminal"
        self.own: list[int] = []
        self.kept: dict[str, int] = {}
        if self.terminal:
            self._size = (launch.number("rows"), launch.number("cols"))
            return
        stdin = (
            os.pipe()
            if launch.kind == "stream"
            else (os.open("/dev/null", os.O_RDONLY), -1)
        )
        stdout, stderr = os.pipe(), os.pipe()
        self.own = [stdin[0], stdout[1], stderr[1]]
        self.kept = {"stdin": stdin[1], "stdout": stdout[0], "stderr": stderr[0]}

    def open_terminal(self) -> None:
        """Open the terminal in the broker.

        MSYS2 runs native programs in it by threads of the process that opened it.
        """
        master, slave = os.openpty()
        size = [each.to_bytes(2, sys.byteorder) for each in (*self._size, 0, 0)]
        fcntl.ioctl(slave, termios.TIOCSWINSZ, b"".join(size))
        modes = termios.tcgetattr(slave)
        modes[0] |= _IUTF8
        termios.tcsetattr(slave, termios.TCSANOW, modes)
        self.own = [slave, slave, slave]
        self.kept.update(stdin=os.dup(master), stdout=master, stderr=-1)

    def install(self) -> None:
        """Make the process's ends the standard streams of this process."""
        if self.terminal:
            os.setsid()
            fcntl.ioctl(self.own[0], termios.TIOCSCTTY, 0)
        for target, source in enumerate(self.own):
            os.dup2(source, target)


def _replace_process(
    program: str, command: list[str], environment: dict[str, str]
) -> None:
    """Run another program in this process; returns only by raising."""
    os.execvpe(program, command, environment)  # noqa: S606 -- an argv, no shell


def _stay_process(command: list[str], environment: dict[str, str]) -> None:
    """Run the broker's program in this process, with no more than an exec leaves.

    An exec would end the threads that serve a terminal in MSYS2.
    """
    for descriptor in map(int, os.listdir("/proc/self/fd")):
        with suppress(OSError):  # The listing's own one is closed already.
            if not os.get_inheritable(descriptor):
                os.close(descriptor)
    os.environ.clear()
    os.environ.update(environment)
    sys.argv = ["-c", *command[command.index(_LOAD) + 1 :]]
    try:
        exec(_LOAD, {"__name__": "__main__"})  # noqa: S102 -- a constant
    finally:
        os._exit(0)


def _spare_from_oom() -> None:
    """Let a guest that runs out of memory lose the process, not its broker."""
    score = "/proc/self/oom_score_adj"
    # Only root may do that, and only Linux has it.
    with suppress(OSError), open(score, "w", encoding="ascii") as file:
        file.write("-500")


def _become_child(launch: _Launch, streams: _Streams, go: int) -> None:
    """Run the command in this forked process once its broker is ready.

    A broker that dies before it is known to a close never lets it start.
    """
    os.close(streams.kept["go"])
    streams.install()
    if streams.terminal:
        launch.environment["SSH_TTY"] = os.ttyname(0)
    # Python ignores the last two; the first would keep a terminal from being closed.
    for number in (_signal.SIGHUP, _signal.SIGPIPE, _signal.SIGXFSZ):
        _signal.signal(number, _signal.SIG_DFL)
    if not os.read(go, 1):
        return
    step = "working directory"
    try:
        os.chdir(text_of(launch.config.get("workdir") or "."))
        if launch.kind != "stream":
            os.umask(launch.umask)
        step = "program"
        _replace_process(launch.command[0], launch.command, launch.environment)
    except (OSError, TypeError, ValueError) as error:
        raise RefusedError("spawn", _explain(step, error)) from None


def _leave_console() -> None:
    """Let go of the console that Windows' SSH server gave this session.

    It ends with the session, and a native program without its console cannot
    start others. MSYS2 gives a new one to a native program that has none.
    """
    if WINDOWS:
        import_module("ctypes").CDLL("kernel32.dll").FreeConsole()


def _become_broker(launch: _Launch, streams: _Streams, go: int) -> None:
    """Fork the command and hold it, detached from the SSH session."""
    os.setsid()
    _leave_console()
    if streams.terminal:
        streams.open_terminal()
    child = os.fork()
    if child == 0:
        _become_child(launch, streams, go)
        return
    null = os.open("/dev/null", os.O_RDWR)
    for descriptor in range(3):
        os.dup2(null, descriptor)
    _spare_from_oom()
    for number in (_signal.SIGTERM, _signal.SIGHUP, _signal.SIGINT):
        _signal.signal(number, _signal.SIG_IGN)
    settings = {
        **streams.kept,
        "child": child,
        "buffer": launch.number("buffer"),
        "group": int(launch.kind == "stream"),
        "resize": termios.TIOCSWINSZ if streams.terminal else 0,
    }
    for descriptor in streams.kept.values():
        if descriptor >= 0:
            fcntl.fcntl(descriptor, fcntl.F_SETFD, 0)
    # The broker keeps nothing of the environment: it may hold secrets.
    environment = {
        name: os.environ[name] for name in ("PATH", "SYSTEMROOT") if name in os.environ
    }
    environment.update(_FRUGAL, LC_ALL="C")
    command = [_broker_name(), "-I", "-S", "-c", _LOAD, launch.directory]
    command += [json.dumps(launch.identity), launch.home]
    command += [f"{name}={value}" for name, value in settings.items()]
    if WINDOWS and streams.terminal:
        launch.environment.clear()
        _stay_process(command, environment)
    else:
        _replace_process(sys.executable, command, environment)


def _broker_name() -> str:
    """Return the broker's name: who ends every ``python`` must not end it.

    Python looks for its library next to the program this names, whether or not
    that exists. Windows knows a process by its program only.
    """
    if WINDOWS:
        return sys.executable
    return os.path.join(os.path.dirname(os.path.realpath(sys.executable)), "opencuria")


def _fork_broker(launch: _Launch) -> None:
    """Start the broker and the process, or raise why they do not run.

    The broker answers ``+`` once it is ready, then the process starts; a ``!``
    and the reason follow if it cannot. The broker gets its program compiled: a
    parser's memory would stay with it.
    """
    streams = _Streams(launch)
    go, streams.kept["go"] = os.pipe()
    answer, streams.kept["status"] = os.pipe()
    streams.kept["program"], source = os.pipe()
    if os.fork() == 0:
        try:
            os.close(source)
            _become_broker(launch, streams, go)
        except RefusedError as refusal:
            os.write(streams.kept["status"], f"!{refusal.reason}".encode())
        except OSError as error:
            os.write(streams.kept["status"], f"!{_explain('broker', error)}".encode())
        finally:
            os._exit(REFUSED)
    for descriptor in {go, *streams.own, *streams.kept.values()} - {-1}:
        os.close(descriptor)
    code = compile(launch.broker, "guest_broker", "exec", optimize=2)
    text = b""
    with suppress(BrokenPipeError), open(source, "wb") as pipe:
        marshal.dump(code, pipe)
    while chunk := os.read(answer, 1024):
        text += chunk
    os.close(answer)
    word, _, reason = text.decode("utf-8", "replace").partition("!")
    if word in ("closed", "exists"):
        raise RefusedError(word)
    if word != "+" or reason:
        raise RefusedError("spawn", reason or word or "the broker ended")


def start(directory: str, config: dict[str, Any]) -> int:
    """Start the process under its broker and print whether it runs."""
    for name in os.listdir("/proc/self/fd"):
        # Whatever this session inherited stays here.
        if int(name) > 2 and os.path.exists(f"/proc/self/fd/{name}"):
            fcntl.fcntl(int(name), fcntl.F_SETFD, fcntl.FD_CLOEXEC)
    launch = _Launch(directory, config)
    try:
        launch.prepare()
        _fork_broker(launch)
    except RefusedError as error:
        refusal = error
    except ValueError:
        # The document is not shown: it may hold secrets.
        refusal = RefusedError("config")
    except OSError as error:
        refusal = RefusedError("spawn", _explain("guest", error))
    else:
        _answer({"ok": True})
        _prune_all(os.path.dirname(directory))
        return 0
    try:
        if refusal.code == "spawn":
            close(directory)
        if refusal.code != "exists":
            # The home of a start that lost against another one is that one's.
            remove_home(launch.home)
    finally:
        reason = {"reason": refusal.reason} if refusal.reason else {}
        _answer({"ok": False, "code": refusal.code, **reason})
    return REFUSED


# --- Close and status -------------------------------------------------------------


def _is_of_previous_boot(identity: dict[str, Any]) -> bool:
    return any(identity.get(name, each) != each for name, each in guest_token().items())


def _is_alive(identity: dict[str, Any]) -> bool:
    """Whether the broker of this identity runs, not a process with its pid."""
    found = process_stat(identity["pid"])
    if found is None or found["state"] == "Z":
        return False
    return all(found[name] == identity[name] for name in ("starttime", "sid", "pgid"))


def _child(identity: dict[str, Any]) -> int | None:
    """Return the process the broker holds while it lives."""
    pid = identity.get("child")
    found = None if pid is None else process_stat(pid)
    if found is None or found["state"] == "Z":
        return None
    # A Windows process gets a new start time with every program it runs.
    same = found["starttime"] == identity["child_starttime"]
    return pid if same or (WINDOWS and _is_alive(identity)) else None


def _keeps_its_group(identity: dict[str, Any]) -> bool:
    """Whether the number of the broker's group still means that group.

    A number is free once its last process ended, and given away again after all
    others: until about ``pid_max`` more processes were made, nobody else has it.
    """
    if _child(identity) is not None:
        return True
    before, now = identity.get("forks"), _fork_count()
    if before is None or now is None:
        return False
    return now - before < int(_read("/proc/sys/kernel/pid_max")) // 2


def _signal_group(group: int, number: int) -> None:
    with suppress(ProcessLookupError):
        os.killpg(group, number)


def _hang_up(identity: dict[str, Any]) -> bool:
    """End a terminal's process, which leads a group of its own."""
    child = _child(identity)
    if child is None:
        return True
    _signal_group(child, _signal.SIGHUP)
    if _await(lambda: _child(identity) is None, HANGUP_GRACE):
        return True
    _signal_group(child, _signal.SIGKILL)
    return _await(lambda: _child(identity) is None, KILL_TIMEOUT)


def _end_group(identity: dict[str, Any], *, finished: bool) -> bool:
    """End the broker and everything it holds; return whether that is proven.

    A process that finished (its exit code is recorded) may have left others
    running on purpose; only its broker ends then.
    """
    group = identity["pgid"]
    if finished:
        if _is_alive(identity):
            os.kill(identity["pid"], _signal.SIGKILL)
        return _await(lambda: not _is_alive(identity), KILL_TIMEOUT)
    if identity.get("terminal") and not _hang_up(identity):
        return False
    if _is_alive(identity):
        # The broker keeps the group's number: it cannot end while we have the lock.
        _signal_group(group, _signal.SIGTERM)
        _pause(TERM_GRACE)
    elif not _keeps_its_group(identity):
        # Never kill a reused group; it proves nothing about the former one, either.
        return not _members(group)
    _signal_group(group, _signal.SIGKILL)
    return _await(
        lambda: not _members(group) and _child(identity) is None, KILL_TIMEOUT
    )


def _pause(seconds: float) -> None:
    select.select([], [], [], seconds)


def _await(ended: Callable[[], bool], timeout: float) -> bool:
    """Wait until signalled processes are gone; whether they are in time."""
    deadline = time.monotonic() + timeout
    while not ended():
        if time.monotonic() >= deadline:
            return False
        _pause(0.02)
    return True


def close(directory: str) -> int:
    """Fence the directory against starts, then end what was started there."""
    os.umask(0o077)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    lock = _lock(directory)
    try:
        fenced = _record_closed(directory)
        identity = _load(directory, "identity")
        if identity is None:
            return 0 if fenced else UNPROVEN
        if _is_of_previous_boot(identity):
            return 0
        finished = os.path.exists(f"{directory}/exit")
        if not _end_group(identity, finished=finished):
            return UNPROVEN
        if os.path.lexists(f"{directory}/socket"):
            os.unlink(f"{directory}/socket")
        remove_home(identity.get("isolated_home"))
        return 0
    finally:
        os.close(lock)


def _record_closed(directory: str) -> bool:
    """Make the tombstone, after which nothing starts, not even a late request.

    A guest without space may not take it: then an identity has the same effect.
    """
    try:
        os.close(os.open(f"{directory}/closed", os.O_WRONLY | os.O_CREAT, 0o600))
    except OSError:
        return False
    return True


def status(directory: str) -> dict[str, object]:
    """Return what the control directory proves about its process.

    ``absent``: never started, or in an earlier boot whose memory is gone;
    ``running``: its broker serves the socket; ``ended``: with the exit code and
    the final stream positions; ``closed``: ended by a close; ``gone``: the guest
    was restarted since; ``lost``: its broker died without a result, a close has
    to look for what is left.
    """
    closed = os.path.exists(f"{directory}/closed")
    identity = _load(directory, "identity")
    if identity is None:
        return {"state": "closed" if closed else "absent"}
    result = _load(directory, "exit")
    if result is not None:
        return {"state": "ended", **result}
    if _is_of_previous_boot(identity):
        return {"state": "gone"}
    # LEGACY(guest-supervisor): processes started before brokers existed have a
    # supervisor without a socket; nobody can attach to it, only close it.
    if "broker" in identity and _is_alive(identity):
        return {"state": "running"}
    return {"state": "closed" if closed else "lost"}


def _prune_all(root: str) -> None:
    """Prune the control directories in use, and those of former runners."""
    with suppress(OSError):  # Others may remove directories meanwhile.
        prune(root)
    # LEGACY(guest-supervisor): runners before 1.0 kept them on the disk.
    if root == CONTROL_ROOT:
        with suppress(OSError):
            prune(FORMER_CONTROL_ROOT)


def prune(root: str) -> None:
    """Remove the records of processes that ended long ago, now and then."""
    now = time.time()
    marker = f"{root}/pruned"
    if os.path.exists(marker) and now - os.path.getmtime(marker) < PRUNE_INTERVAL:
        return
    with open(marker, "w", encoding="ascii") as file:
        file.write("")
    for name in filter(_CONTROL_DIRECTORY.fullmatch, os.listdir(root)):
        directory = f"{root}/{name}"
        old = now - os.path.getmtime(directory) >= PRUNE_AGE
        if old and status(directory)["state"] not in ("running", "lost"):
            run(["/bin/rm", "-rf", "--", directory])


def main(arguments: list[str]) -> int:
    """Do what the runner asks for."""
    directory, action = arguments[:2]
    if action == "start":
        return start(directory, json.loads(arguments[2]))
    if action == "close":
        try:
            return close(directory)
        except FileNotFoundError:
            # Its broker was told to forget it and removed the directory.
            return close(directory)
    if action not in ("status", "token"):
        return 127
    _answer(status(directory) if action == "status" else {**guest_token()})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
