"""Managed processes: how the guest's launcher starts, closes and inspects them.

The programs that run in the guest are the modules ``guest_launcher``,
``guest_broker`` and ``guest_relay``, each joined with the guest module it
imports. Commands and environments travel on standard input, never in an argv or
in the guest's control records.
"""

from __future__ import annotations

import inspect
import json
import re
import struct
from dataclasses import dataclass, field
from types import ModuleType
from typing import Literal

from . import (
    guest_agent_env,
    guest_broker,
    guest_channels,
    guest_launcher,
    guest_relay,
)
from .agent_env import (
    ISOLATED_AGENT_CONFIG_ROOT,
    ProcessProfile,
    isolated_agent_env,
    isolated_agent_env_preamble,
    isolated_agent_profile,
    validate_config_root,
)
from .json_values import is_dict
from .stream_wrapper import validated_env

#: Empty lines, comments and the imports of what is joined.
_LEFT_OUT = re.compile(
    r"^(?: *(?:#.*)?|from __future__ .*|from \.\w+ import (?:\([^)]*\)|.*))\n",
    re.MULTILINE,
)


def _program(*modules: ModuleType) -> str:
    """Join guest modules to one program, each after those it imports.

    It travels in an argv of limited length.
    """
    parts = [_LEFT_OUT.sub("", inspect.getsource(module)) for module in modules]
    return "\n".join(["from __future__ import annotations", *parts])


LAUNCHER = _program(guest_agent_env, guest_launcher)
BROKER = _program(guest_channels, guest_broker)
RELAY = _program(guest_relay)

#: Bytes of output the guest holds until the runner confirms them; the process
#: waits while there are more.
OUTPUT_LIMIT = 4 * 1024 * 1024

#: ``stream``: piped input, ends with its whole group. ``command``: no input,
#: ends with its main process, like a command of an SSH session. ``terminal``:
#: a pseudo terminal, whose oldest output is dropped instead of kept.
ProcessKind = Literal["stream", "command", "terminal"]


@dataclass(frozen=True)
class TerminalSize:
    """Columns and rows of a terminal."""

    cols: int = 80
    rows: int = 24


@dataclass(frozen=True)
class ProcessLaunch:
    """A guest process to start: argv, environment and supervision.

    ``control_path`` makes it managed: a broker in the guest holds it below
    that directory, fenced against ``expected_token`` (the guest incarnation it
    was started in), and it outlives runner restarts. ``process_profile`` with
    ``isolated_home`` runs it as an isolated agent or credential-free helper.
    """

    command: list[str]
    workdir: str | None = None
    #: Carries the agent's authentication variables: never part of a repr.
    env: dict[str, str] | None = field(default=None, repr=False)
    control_path: str | None = None
    expected_token: dict[str, str] | None = None
    process_profile: ProcessProfile | None = None
    isolated_home: str | None = None
    kind: ProcessKind = "stream"
    #: Of a process of the kind ``terminal``.
    size: TerminalSize = TerminalSize()
    output_limit: int = OUTPUT_LIMIT


#: What is known about a managed process: ``absent``: it never started in this boot
#: of the guest; ``running``: a broker serves it; ``ended``: with its exit code;
#: ``closed``: by a close; ``gone``: the guest was restarted; ``lost``: its broker
#: died without a result, only a close can tell what is left; ``replaced``: another
#: client took it over; ``detached``: this client left it.
ProcessStatus = Literal[
    "absent", "running", "ended", "closed", "gone", "lost", "replaced", "detached"
]
#: Those the guest reports.
_GUEST_STATUS: dict[object, ProcessStatus] = {
    "absent": "absent",
    "running": "running",
    "ended": "ended",
    "closed": "closed",
    "gone": "gone",
    "lost": "lost",
}


def guest_number(value: object) -> int | None:
    """Return a code or position a guest reported, None if it cannot be one.

    The runner's state files hold no larger numbers.
    """
    return value if isinstance(value, int) and 0 <= value < 2**63 else None


@dataclass(frozen=True)
class ProcessState:
    """What is known about a managed process, and its result once it ended."""

    status: ProcessStatus
    code: int | None = None
    #: The positions after its last output.
    stdout: int | None = None
    stderr: int | None = None

    @classmethod
    def parse(cls, text: str) -> ProcessState:
        """Read the answer of :func:`managed_status_argv`."""
        answer: object = json.loads(text)
        if not is_dict(answer) or answer.get("state") not in _GUEST_STATUS:
            raise ValueError("Invalid managed process state")
        return cls(
            _GUEST_STATUS[answer["state"]],
            *(guest_number(answer.get(name)) for name in ("code", "stdout", "stderr")),
        )


class ProcessGoneError(RuntimeError):
    """Nobody can be attached to the managed process (any more)."""

    def __init__(self, state: ProcessState) -> None:
        super().__init__(f"The process is not available: {state.status}")
        self.state = state


class ProcessExistsError(RuntimeError):
    """This control path had a start before: attach to its process instead."""


@dataclass(frozen=True)
class ProcessOutput:
    """A piece of an output stream; without data the stream ended."""

    #: Of the first byte, counted from the start of the process.
    position: int
    data: bytes


@dataclass(frozen=True)
class OutputPositions:
    """Where to continue each stream; None: with the oldest output there is."""

    stdout: int | None = None
    stderr: int | None = None


def validate_guest_token(token: object) -> dict[str, str]:
    """Validate non-secret physical guest incarnation evidence."""
    if not is_dict(token) or set(token) != {"boot_id", "init_starttime"}:
        raise ValueError("Invalid managed guest token")
    boot_id, init_starttime = token["boot_id"], token["init_starttime"]
    if not (
        isinstance(boot_id, str)
        and isinstance(init_starttime, str)
        and 0 < len(boot_id) <= 128
        and 0 < len(init_starttime) <= 128
        and init_starttime.isdigit()
    ):
        raise ValueError("Invalid managed guest token")
    return {"boot_id": boot_id, "init_starttime": init_starttime}


def managed_argv(
    launch: ProcessLaunch, *, config_root: str = ISOLATED_AGENT_CONFIG_ROOT
) -> list[str]:
    """Return the start command; :func:`managed_input` belongs on its input."""
    config: dict[str, object] = {
        "kind": launch.kind,
        "workdir": launch.workdir,
        "isolated_agent": None,
        "expected_token": validate_guest_token(launch.expected_token),
        "buffer": launch.output_limit,
        "cols": launch.size.cols,
        "rows": launch.size.rows,
    }
    marker: list[str] = []
    if launch.process_profile is not None:
        marker = ["env", "OPENCURIA_ISOLATED_AGENT=1"]
        config["isolated_agent"] = _isolation(launch, config_root)
    argv = ["python3", "-I", "-S", "-u", "-c", LAUNCHER, _control_path(launch)]
    return [*marker, *argv, "start", json.dumps(config)]


def managed_input(
    launch: ProcessLaunch, *, config_root: str = ISOLATED_AGENT_CONFIG_ROOT
) -> bytes:
    """Return the start command's input: environment, argv and the broker."""
    if launch.process_profile is not None:
        environment = isolated_agent_env_preamble(
            launch.env,
            config_root=config_root,
            process_profile=launch.process_profile,
        )
    else:
        environment = _document(validated_env(launch.env))
    return environment + _document(launch.command) + _document(BROKER)


def _document(value: object) -> bytes:
    """Encode a JSON document with its length in front."""
    text = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    try:
        encoded = text.encode()
    except UnicodeEncodeError:
        # Without its context: that one quotes the document.
        raise ValueError("The command or environment is not valid text") from None
    if len(encoded) > guest_launcher.LAUNCH_FRAME_LIMIT:
        raise ValueError("The process has too long a command or environment")
    return struct.pack("!I", len(encoded)) + encoded


def _isolation(launch: ProcessLaunch, config_root: str) -> dict[str, object]:
    """Return what the guest checks an isolated launch against."""
    _validate_isolated_launch(launch)
    process_profile = launch.process_profile or "agent"
    profile = "claude"
    if launch.env is not None or process_profile != "agent":
        isolated_agent_env(
            launch.env, config_root=config_root, process_profile=process_profile
        )
        profile, config_root = isolated_agent_profile(
            launch.env or {}, config_root, process_profile=process_profile
        )
    return {
        "home": launch.isolated_home,
        "path": (
            guest_agent_env.ISOLATED_CODEX_PATH
            if profile == "codex"
            else guest_agent_env.ISOLATED_AGENT_PATH
        ),
        "profile": profile,
        "config_root": validate_config_root(config_root),
    }


def _control_path(launch: ProcessLaunch) -> str:
    """Return the durable control directory a managed launch requires."""
    if not launch.control_path:
        raise ValueError("Managed streams require a control path")
    return launch.control_path


def _validate_isolated_launch(launch: ProcessLaunch) -> None:
    """Require the runner-generated home, a NUL-free argv and an absolute workdir."""
    home = launch.isolated_home
    if home is None or not guest_agent_env.ISOLATED_HOME.match(home):
        raise ValueError("Invalid isolated agent home")
    if not launch.command or any(
        not argument or "\x00" in argument for argument in launch.command
    ):
        raise ValueError("Invalid isolated agent command")
    workdir = launch.workdir
    if workdir is None or not workdir.startswith("/") or "\x00" in workdir:
        raise ValueError("Invalid isolated agent workdir")


def managed_close_argv(control_path: str) -> list[str]:
    """Return the fenced close command; nonzero means closure is unverified."""
    return ["python3", "-I", "-S", "-u", "-c", LAUNCHER, control_path, "close"]


def managed_status_argv(control_path: str) -> list[str]:
    """Return the command that prints what the guest knows about a process."""
    return ["python3", "-I", "-S", "-u", "-c", LAUNCHER, control_path, "status"]


def guest_token_argv() -> list[str]:
    """Return the command that prints the guest's incarnation token."""
    return ["python3", "-I", "-S", "-u", "-c", LAUNCHER, "", "token"]


def broker_socket(control_path: str) -> str:
    """Return the guest path of a managed process's socket."""
    return f"{control_path}/socket"


def relay_argv(control_path: str) -> list[str]:
    """Return the command that connects its session with that socket."""
    return ["python3", "-I", "-S", "-u", "-c", RELAY, broker_socket(control_path)]
