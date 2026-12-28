"""Read-only Bash allowlist for Explore tools and provider hooks.

These command rules block common escape patterns, but are not a shell sandbox.
"""

from __future__ import annotations

import posixpath
import re
import shlex
from collections.abc import Callable

_SHELL_META = frozenset({"<", ">", "|", ";", "&", "`", "$", "\\", "\n"})
_READ_ONLY_COMMANDS = frozenset(
    {
        "cat",
        "cd",
        "grep",
        "head",
        "ls",
        "pwd",
        "stat",
        "tail",
        "test",
        "which",
        "wc",
    }
)
_READ_GIT = frozenset(
    {"diff", "grep", "log", "ls-files", "rev-parse", "show", "status"}
)
_CONFIG_READ = frozenset(
    {"--get", "--get-all", "--get-regexp", "--list", "--get-color"}
)
#: Long options of Git reads that run a program, write a file or set options.
_GIT_ESCAPES = (
    "--config-env",
    "--ext-diff",
    "--open-files-in-pager",
    "--output",
    "--textconv",
)
#: ripgrep options that run the program they name.
_RG_PROGRAMS = frozenset({"--pre", "--hostname-bin"})
#: What package queries may carry: other options run programs or write logs.
_PACKAGE_OPTIONS = frozenset(
    {
        "--all",
        "--depth",
        "--files",
        "--format",
        "--global",
        "--json",
        "--local",
        "--long",
        "--not-required",
        "--outdated",
        "--parseable",
        "--user",
        "--verbose",
        "-a",
        "-f",
        "-g",
        "-l",
        "-o",
        "-v",
    }
)


def _base(token: str) -> str:
    """Normalize a command basename for conservative policy classification."""
    return token.rsplit("/", 1)[-1].lower()


def _option(argument: str) -> str:
    """Return the option of ``--name=value``."""
    return argument.partition("=")[0]


def _trusted_executable(token: str) -> bool:
    """Allow builtins/PATH executables and common system bin paths, not cwd files."""
    if not token:
        return False
    if "/" not in token:
        return True
    normalized = posixpath.normpath(token)
    return normalized.startswith(("/bin/", "/usr/bin/", "/usr/local/bin/"))


def _git_branch_may_mutate(arguments: list[str]) -> bool:
    """Reject branch writes, unknown flags, and combined flags."""
    if not arguments:
        return False
    if any(
        arg
        in {
            "-d",
            "-D",
            "--delete",
            "-m",
            "-M",
            "--move",
            "-c",
            "-C",
            "--copy",
            "-f",
            "--force",
        }
        for arg in arguments
    ):
        return True
    list_flags = {
        "-l",
        "--list",
        "-a",
        "--all",
        "-r",
        "--remotes",
        "-v",
        "-vv",
        "--merged",
        "--no-merged",
        "--contains",
        "--no-contains",
        "--points-at",
        "--format",
        "--sort",
    }
    value_flags = {
        "--merged",
        "--no-merged",
        "--contains",
        "--no-contains",
        "--points-at",
    }
    listing = False
    positional: list[str] = []
    index = 0
    while index < len(arguments):
        arg = arguments[index]
        if arg in list_flags:
            listing = True
            if arg in {"--format", "--sort"}:
                if index + 1 >= len(arguments):
                    return True
                index += 1
            elif (
                arg in value_flags
                and index + 1 < len(arguments)
                and not arguments[index + 1].startswith("-")
            ):
                index += 1
        elif arg.startswith("-"):
            return True
        else:
            positional.append(arg)
        index += 1
    return bool(positional) and not listing


def _git_read_escapes(command: str, arguments: list[str]) -> bool:
    """Detect reads that run a program or write a file, also when abbreviated."""
    for argument in arguments:
        option = _option(argument)
        if option in {"-O", "-o", "-c"}:
            return True
        # `git grep -Oprogram`, also behind other short options.
        if command == "grep" and re.match(r"-[^-]*O", argument):
            return True
        if (
            option.startswith("--")
            and option not in {"--", "--text"}
            and any(escape.startswith(option) for escape in _GIT_ESCAPES)
        ):
            return True
    return False


def _git_may_mutate(arguments: list[str]) -> bool:
    """Classify known Git reads; fail closed for all unknown commands."""
    if not arguments:
        return True
    command, *args = arguments
    command = command.lower()
    if command == "branch":
        return _git_branch_may_mutate(args)
    if command == "remote":
        return any(arg not in {"-v", "--verbose"} for arg in args)
    if command == "config":
        write_flags = {
            "--add",
            "--append",
            "--replace-all",
            "--unset",
            "--unset-all",
            "--remove-section",
            "--rename-section",
            "--edit",
            "-e",
        }
        return (
            "--" in args
            or any(arg in write_flags for arg in args)
            or not any(arg in _CONFIG_READ for arg in args)
            or any(arg.startswith("--config-env") for arg in args)
        )
    if command in _READ_GIT:
        return _git_read_escapes(command, args)
    return True


def _find_may_mutate(arguments: list[str]) -> bool:
    """Detect find command execution and every file-output option variant."""
    for token in arguments:
        flag = token.lower()
        if flag in {"-delete", "-exec", "-execdir", "-ok", "-okdir"}:
            return True
        if flag.startswith(("-fprint", "-fprintf", "-fls")):
            return True
    return False


def _sed_is_print_only(arguments: list[str]) -> bool:
    """Allow a small print-only sed grammar and reject in-place switches."""
    script: str | None = None
    read_switches = {"-n", "--quiet", "--silent", "-E", "-r", "--regexp-extended"}
    for token in arguments:
        flag = token.lower()
        # GNU sed accepts -iSUFFIX and --in-place=SUFFIX. Inspect the entire
        # argument list, including tokens after the script and input files.
        if flag.startswith(("-i", "--in-place")):
            return False
        if script is None and token in read_switches:
            continue
        if token.startswith("-"):
            return False
        if script is None:
            script = token
    return bool(
        script and re.fullmatch(r"(?:\d+(?:,\d+)?p|p)(?:;(?:\d+(?:,\d+)?p|p))*", script)
    )


def _safe_package_query(name: str, args: list[str]) -> bool:
    """Allow only recognized package-manager information queries."""
    if any(
        arg.startswith("-") and _option(arg) not in _PACKAGE_OPTIONS for arg in args[1:]
    ):
        return False
    if name == "pip" or re.fullmatch(r"pip3(?:\.\d+)?", name):
        if not args:
            return False
        return args[0] in {
            "--version",
            "-V",
            "--help",
            "help",
            "list",
            "show",
            "freeze",
            "check",
        }
    if name in {"npm", "pnpm", "yarn"}:
        if not args:
            return False
        return args[0] in {
            "--version",
            "-v",
            "--help",
            "help",
            "root",
            "list",
            "ls",
            "view",
            "info",
            "show",
            "outdated",
            "explain",
            "why",
        }
    return False


_PIP = re.compile(r"pip(?:3(?:\.\d+)?)?")
_VERSION_FLAGS = frozenset({"--version", "-V", "-v"})

#: Commands that are safe only with some arguments: (base name, arguments) -> safe.
_ARGUMENT_CHECKS: dict[str, Callable[[str, list[str]], bool]] = {
    "rg": lambda _name, args: all(_option(arg) not in _RG_PROGRAMS for arg in args),
    "find": lambda _name, args: not _find_may_mutate(args),
    "git": lambda _name, args: not _git_may_mutate(args),
    "sed": lambda _name, args: _sed_is_print_only(args),
    "pip": _safe_package_query,
    "npm": _safe_package_query,
    "pnpm": _safe_package_query,
    "yarn": _safe_package_query,
    "ruff": lambda _name, args: bool(args) and args[0] in _VERSION_FLAGS,
    "command": lambda _name, args: bool(args) and args[0] in {"-v", "-V"},
}


def _simple_command(command: str) -> list[str] | None:
    """Return the tokens of a metacharacter-free command of a trusted program."""
    if not command.strip() or any(char in command for char in _SHELL_META):
        return None
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError:
        return None
    if not tokens or not _trusted_executable(tokens[0]):
        return None
    return tokens


def shell_command_is_explore_safe(command: str) -> bool:
    """Allow simple read research only; deny tests, lint and preprocessors."""
    tokens = _simple_command(command)
    if tokens is None:
        return False
    name, arguments = _base(tokens[0]), tokens[1:]
    if name in _READ_ONLY_COMMANDS:
        return True
    check = _ARGUMENT_CHECKS.get("pip" if _PIP.fullmatch(name) else name)
    return check is not None and check(name, arguments)


__all__ = ["shell_command_is_explore_safe"]
