"""What an isolated agent's process gets, and nothing else of its guest.

A part of the program ``guest_launcher``: it checks the environment of an agent
once more in the guest, makes its home and removes that. The runner checks by
the same tables before it sends a launch (``agent_env``).

A module of its own, it needs Python 3.8 and nothing but the standard library.
"""

from __future__ import annotations

import os
import re
import sys

WINDOWS = sys.platform in ("cygwin", "msys")

ISOLATED_AGENT_PATH = "/usr/local/bin:/usr/bin:/bin"
#: Mirrors ``artifacts.codex_artifact.VERSION`` (this program runs without the
#: runner's modules); a project test keeps the two equal.
CODEX_VERSION = "0.179.0"
ISOLATED_CODEX_PATH = (
    f"/opt/opencuria/runtimes/codex-agent/{CODEX_VERSION}/codex-path:"
    + ISOLATED_AGENT_PATH
)
ISOLATED_HOME = re.compile(r"\A/tmp/opencuria-agent-home-[0-9a-f]{32}\Z")

#: Appended to the isolated agent PATH inside Windows guests (MSYS2 Python).
WINDOWS_AGENT_PATH = (
    ":/c/Windows/System32:/c/Windows:/c/Windows/System32/Wbem"
    ":/c/Windows/System32/WindowsPowerShell/v1.0"
)

#: Machine-wide Windows variables an isolated agent keeps (never secrets).
#: Without them native programs misbehave, e.g. the shell creates
#: ``%SystemDrive%\ProgramData`` literally below the working directory.
WINDOWS_SYSTEM_ENV = (
    "SYSTEMDRIVE",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "OS",
    "PROGRAMDATA",
    "ALLUSERSPROFILE",
    "PUBLIC",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "PROGRAMW6432",
    "COMMONPROGRAMFILES",
    "COMMONPROGRAMFILES(X86)",
    "COMMONPROGRAMW6432",
    "PROCESSOR_ARCHITECTURE",
    "PROCESSOR_IDENTIFIER",
    "PROCESSOR_LEVEL",
    "PROCESSOR_REVISION",
    "NUMBER_OF_PROCESSORS",
    "COMPUTERNAME",
    "USERNAME",
    "USERDOMAIN",
    "TEMP",
    "TMP",
)

AGENT_DESKTOP_ENV = {"DISPLAY": ":1", "XAUTHORITY": "/root/.Xauthority"}
AGENT_AUTH_ENV = frozenset({"ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"})
AGENT_FIXED_ENV = {
    "CLAUDE_CODE_ENTRYPOINT": "sdk-py",
    "CLAUDE_CODE_SDK_READS_SESSION_STATE": "1",
    "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS": "1",
    "DISABLE_UPDATES": "1",
    "DISABLE_TELEMETRY": "1",
    "DISABLE_ERROR_REPORTING": "1",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "CLAUDE_CODE_FORK_SUBAGENT": "0",
    "CLAUDE_CODE_ENABLE_TASKS": "0",
}
#: The version of the backend's SDK; a later backend with a newer one is served, too.
AGENT_SDK_VERSION = re.compile(r"[0-9]{1,6}(?:\.[0-9a-z]{1,12}){1,4}")
#: Settings that are ``0`` or ``1`` where they are given.
AGENT_FLAG_ENV = frozenset(
    {
        "DISABLE_AUTOUPDATER",
        "CLAUDE_CODE_DISABLE_NON_ESSENTIAL_MODEL_CALLS",
        "CLAUDE_CODE_DISABLE_NON_ESSENTIAL_TRAFFIC",
        "ENABLE_CLAUDEAI_MCP_SERVERS",
        "CLAUDE_CODE_ENABLE_FINE_GRAINED_TOOL_STREAMING",
    }
)
#: Settings that are integers up to 128 where they are given.
AGENT_LIMIT_ENV = frozenset(
    {
        "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH",
        "CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS",
        "MAX_CONCURRENT_SUBAGENTS",
    }
)
AGENT_ENV_ALLOWLIST = (
    AGENT_AUTH_ENV
    | {"CLAUDE_CONFIG_DIR", "CLAUDE_AGENT_SDK_VERSION"}
    | set(AGENT_FIXED_ENV)
    | AGENT_FLAG_ENV
    | AGENT_LIMIT_ENV
)
CODEX_ENV_ALLOWLIST = frozenset({"CODEX_HOME", "OPENCURIA_CODEX_API_KEY"})
#: An absolute path of plain components.
CONFIG_ROOT = re.compile(r"(?:/(?!\.{1,2}(?:/|\Z))[A-Za-z0-9_.-]+)+")
AGENT_CONFIG_SESSION = re.compile(
    r"(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|"
    r"[A-Za-z0-9_-]{1,40}-[0-9a-f]{12})"
)
CODEX_CONFIG_SESSION = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
AGENT_CONFIG_RESUME = re.compile(r"resume-[0-9a-f]{16}")

#: Largest environment of an isolated process.
ISOLATED_ENV_LIMIT = 256 * 1024


def require(condition: object) -> None:
    """Refuse a launch whose request is not exactly as the runner makes it."""
    if not condition:
        raise ValueError("The launch request does not match what the runner creates")


def text_of(value: object) -> str:
    """Return a member of the launch that has to be a text."""
    require(isinstance(value, str))
    return str(value)


def run(argv: list[str]) -> str:
    """Run a system program to completion and return its output."""
    source, target = os.pipe()
    pid = os.posix_spawn(
        argv[0], argv, os.environ, file_actions=[(os.POSIX_SPAWN_DUP2, target, 1)]
    )
    os.close(target)
    with open(source, encoding="utf-8", errors="replace") as output:
        text = output.read()
    if os.waitpid(pid, 0)[1] != 0:
        raise OSError(f"{argv[0]} failed")
    return text


def remove_home(home: object) -> None:
    """Remove an isolated home, never anything else."""
    if not isinstance(home, str) or not ISOLATED_HOME.match(home):
        return
    if os.path.isdir(home) and not os.path.islink(home):
        run(["/bin/rm", "-rf", "--", home])


def _check_explicit(profile: str, members: dict[str, object]) -> dict[str, str]:
    """Return the explicit environment: allowed names, bounded values."""
    allowed: set[str] = set()
    if profile != "helper":
        allowed |= CODEX_ENV_ALLOWLIST if profile == "codex" else AGENT_ENV_ALLOWLIST
        allowed |= set(AGENT_DESKTOP_ENV)
    explicit: dict[str, str] = {}
    for name, value in members.items():
        text = text_of(value)
        require(name in allowed and len(text) <= 8192 and "\x00" not in text)
        explicit[name] = text
    desktop = {name: explicit[name] for name in AGENT_DESKTOP_ENV if name in explicit}
    require(not desktop or desktop == AGENT_DESKTOP_ENV)
    return explicit


def _check_claude(explicit: dict[str, str]) -> None:
    """Require exactly one credential and the settings of the SDK's client."""
    credentials = [explicit[name] for name in AGENT_AUTH_ENV if name in explicit]
    require(len(credentials) == 1 and credentials[0].strip())
    require(AGENT_FIXED_ENV.items() <= explicit.items())
    version = explicit.get("CLAUDE_AGENT_SDK_VERSION", "")
    require(AGENT_SDK_VERSION.fullmatch(version))
    require(all(explicit.get(name, "0") in ("0", "1") for name in AGENT_FLAG_ENV))
    for name in AGENT_LIMIT_ENV:
        limit = explicit.get(name, "0")
        require(limit.isdigit() and len(limit) <= 3 and int(limit) <= 128)


def _check_config_directory(profile: str, directory: str, config_root: str) -> None:
    """Require the session's own directory below the root, without symlinks."""
    prefix = config_root.rstrip("/") + "/"
    require(directory.startswith(prefix))
    parts = directory[len(prefix) :].split("/")
    session = CODEX_CONFIG_SESSION if profile == "codex" else AGENT_CONFIG_SESSION
    require(len(parts) in (2, 3) and session.fullmatch(parts[0]))
    require(parts[1] == "config")
    require(len(parts) == 2 or AGENT_CONFIG_RESUME.fullmatch(parts[2]))
    current = "/"
    for component in config_root.strip("/").split("/") + parts:
        current = os.path.join(current, component)
        require(os.path.isdir(current) and not os.path.islink(current))


def isolated_environment(
    isolated: dict[str, object], members: dict[str, object]
) -> dict[str, str]:
    """Return the whole environment of an isolated process and make its home."""
    require(os.environ.get("OPENCURIA_ISOLATED_AGENT") == "1")
    home = text_of(isolated.get("home"))
    require(ISOLATED_HOME.match(home))
    config_root = text_of(isolated.get("config_root"))
    require(CONFIG_ROOT.fullmatch(config_root))
    profile = text_of(isolated.get("profile"))
    require(profile in ("claude", "codex", "helper"))
    explicit = _check_explicit(profile, members)
    if profile == "claude":
        _check_claude(explicit)
        directory = text_of(explicit.get("CLAUDE_CONFIG_DIR"))
        _check_config_directory(profile, directory, config_root)
    elif profile == "codex":
        directory = text_of(explicit.get("CODEX_HOME"))
        _check_config_directory(profile, directory, config_root)
        require(explicit.get("OPENCURIA_CODEX_API_KEY", "-").strip())
    path = ISOLATED_CODEX_PATH if profile == "codex" else ISOLATED_AGENT_PATH
    require(isolated.get("path") == path)
    environment = {"PATH": path, "HOME": home}
    require(not os.path.lexists(home) or os.path.isdir(home))
    os.makedirs(home, mode=0o700, exist_ok=True)
    require(not os.path.islink(home))
    os.chmod(home, 0o700)
    if WINDOWS:
        environment.update(_windows_environment(path, home, claude=profile == "claude"))
    environment.update(explicit)
    return environment


def _windows_environment(path: str, home: str, *, claude: bool) -> dict[str, str]:
    """Return what native Windows agents need besides PATH and HOME.

    The system directories (PowerShell, cmd) and machine variables; the
    isolated home is their user profile, as HOME is on Linux guests. Claude
    Code runs its Bash tool in MSYS2.
    """
    system = {name.upper(): value for name, value in os.environ.items()}
    environment = {name: system[name] for name in WINDOWS_SYSTEM_ENV if name in system}
    profile = run(["/usr/bin/cygpath", "-w", home]).strip()
    for name in ("AppData/Roaming", "AppData/Local"):
        os.makedirs(f"{home}/{name}", mode=0o700, exist_ok=True)
    environment.update(
        PATH=path + WINDOWS_AGENT_PATH,
        USERPROFILE=profile,
        APPDATA=profile + "\\AppData\\Roaming",
        LOCALAPPDATA=profile + "\\AppData\\Local",
    )
    if claude:
        environment["CLAUDE_CODE_GIT_BASH_PATH"] = "C:\\msys64\\usr\\bin\\bash.exe"
    return environment
