"""Test runners run as their configs say: no command hands them an argument that changes the run.

The not-run reporters (``vitest.notRun.ts``, ``mobile/test/setup.notRun.cjs``), the
random order and the coverage settings live in the committed configs, which
``mobile/test/project/everyTestRuns.test.ts`` pins; a command-line argument
overrides a config: ``--reporter=default`` drops the not-run reporter,
``--sequence.shuffle=false`` or ``--randomize=false`` the random order, ``-t``,
``--project``, ``--config`` of another file or a file argument run fewer tests,
``--passWithNoTests`` accepts a run without one, a Stryker flag moves its
thresholds. Every command that starts Vitest, Jest or Stryker (an npm script of
any manifest, a step of a workflow or action) may pass only the arguments
``ALLOWED`` names. Arguments forwarded to an npm script
(``npm run test:coverage -- --reporter=dot``, or a positional one) reach the
runners it starts the same way, so a script that starts a runner gets none.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import cast

#: Workflow and action files whose ``run:`` steps are commands.
WORKFLOWS = re.compile(r"\.github/(?:workflows/[^/]+|actions/[^/]+/action)\.ya?ml")
_RUN = re.compile(r"^(\s*)(?:-\s+)?run:\s*(.*)$")
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
_OPERATORS = frozenset({"&&", "||", ";", "|", "&", "(", ")", ";;", "|&"})
_NPM_RUN = frozenset({"run", "run-script", "rum", "urn"})
_NPM_TEST = frozenset({"test", "t", "tst"})
_WORKSPACE = frozenset({"-w", "--workspace"})
_ALL_WORKSPACES = frozenset({"-ws", "--workspaces"})
#: The first token of a line the shell lexer cannot split (unbalanced quotes).
UNREADABLE = "<unreadable>"
_MENTIONS_RUNNER = re.compile(r"\b(?:vitest|jest|stryker|npm)\b")


@dataclass(frozen=True)
class Arguments:
    """What a runner may get: subcommands, flags, flags with a value, files."""

    subcommands: frozenset[str] = frozenset()
    flags: frozenset[str] = frozenset()
    valued: Mapping[str, re.Pattern[str]] = field(
        default_factory=dict[str, re.Pattern[str]]
    )
    positional: re.Pattern[str] | None = None


#: The committed configs the runners read (everyTestRuns.test.ts pins them).
_VITEST_CONFIG = re.compile(r"(?:[\w.-]+/)*vitest\.config\.ts")
_JEST_CONFIG = re.compile(r"jest\.config\.cjs")
_STRYKER_CONFIG = re.compile(r"stryker\.\w+\.config\.mjs")

ALLOWED: Mapping[str, Arguments] = {
    "vitest": Arguments(
        subcommands=frozenset({"run"}),
        flags=frozenset({"--coverage"}),
        valued={"--config": _VITEST_CONFIG},
    ),
    "jest": Arguments(
        flags=frozenset({"--coverage", "--runInBand"}),
        valued={"--config": _JEST_CONFIG, "--maxWorkers": re.compile(r"\d+%?")},
    ),
    "stryker": Arguments(subcommands=frozenset({"run"}), positional=_STRYKER_CONFIG),
}


@dataclass(frozen=True)
class NpmRun:
    """An ``npm run``: the script, the workspaces it runs in, forwarded arguments."""

    script: str
    workspaces: tuple[str, ...] | None
    forwarded: tuple[str, ...]


def commands(text: str) -> Iterator[list[str]]:
    """Split shell text into simple commands (tokens between operators)."""
    for line in text.replace("\\\n", " ").splitlines():
        lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        try:
            tokens = list(lexer)
        except ValueError:
            yield [UNREADABLE, line]
            continue
        command: list[str] = []
        for token in tokens:
            if token in _OPERATORS:
                yield command
                command = []
            else:
                command.append(token)
        yield command


def _program(tokens: list[str]) -> list[str]:
    """Drop environment assignments and launchers (``npx``, ``npm exec --``)."""
    rest = list(tokens)
    while rest and _ASSIGNMENT.match(rest[0]):
        rest = rest[1:]
    if rest[:2] == ["npm", "exec"]:
        rest = rest[2:]
    while rest and (rest[0] == "npx" or rest[0].startswith("-")):
        rest = rest[1:]
    return rest


def runner_call(tokens: list[str]) -> tuple[str, list[str]] | None:
    """Return the runner a command starts and its arguments, if it starts one."""
    rest = _program(tokens)
    if rest[:1] == ["node"] and len(rest) > 1:
        path = PurePosixPath(rest[1])
        names = [path.stem, *path.parts]
        runner = next((name for name in names if name in ALLOWED), None)
        return None if runner is None else (runner, rest[2:])
    if rest and PurePosixPath(rest[0]).name in ALLOWED:
        return PurePosixPath(rest[0]).name, rest[1:]
    return None


def argument_problems(runner: str, arguments: list[str]) -> list[str]:
    """Return the arguments of a runner call that ``ALLOWED`` does not name."""
    allowed = ALLOWED[runner]
    problems: list[str] = []
    pending = list(arguments)
    first = True
    while pending:
        argument = pending.pop(0)
        name, equals, value = argument.partition("=")
        if name in allowed.valued:
            if not equals:
                value = pending.pop(0) if pending else ""
            if not allowed.valued[name].fullmatch(value):
                problems.append(f"{name} {value}".strip())
        elif not _allowed_word(allowed, argument, first=first):
            problems.append(argument)
        first = False
    return problems


def _allowed_word(allowed: Arguments, argument: str, *, first: bool) -> bool:
    if argument in allowed.flags:
        return True
    if first and argument in allowed.subcommands:
        return True
    return allowed.positional is not None and bool(
        allowed.positional.fullmatch(argument)
    )


def _npm_options(rest: list[str]) -> tuple[tuple[str, ...] | None, list[str]]:
    """Split the words after ``npm run`` into workspaces and the other positional words."""
    workspaces: list[str] = []
    every = False
    positional: list[str] = []
    while rest:
        word = rest.pop(0)
        option, equals, value = word.partition("=")
        if word == "--":
            positional.extend(["--", *rest])
            break
        if option in _WORKSPACE:
            workspaces.append(value if equals else (rest.pop(0) if rest else ""))
        elif word in _ALL_WORKSPACES:
            every = True
        elif not word.startswith("-"):
            positional.append(word)
    return (None if every else tuple(workspaces)), positional


def npm_run(tokens: list[str]) -> NpmRun | None:
    """Return the npm script a command runs, if it runs one."""
    rest = list(tokens)
    while rest and _ASSIGNMENT.match(rest[0]):
        rest = rest[1:]
    if rest[:1] != ["npm"] or rest[1:2] == []:
        return None
    command = rest[1]
    workspaces, positional = _npm_options(rest[2:])
    if command in _NPM_TEST:
        script = "test"
    elif command in _NPM_RUN and positional[:1] not in ([], ["--"]):
        script, positional = positional[0], positional[1:]
    else:
        return None
    forwarded = tuple(word for word in positional if word != "--")
    return NpmRun(script, workspaces, forwarded)


def _scripts_of(text: str) -> dict[str, str]:
    try:
        data: object = json.loads(text)
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    scripts = cast("dict[str, object]", data).get("scripts")
    if not isinstance(scripts, dict):
        return {}
    entries = cast("dict[str, object]", scripts)
    return {str(name): str(value) for name, value in entries.items()}


def manifest_scripts(texts: Mapping[str, str | None]) -> dict[str, dict[str, str]]:
    """Return the scripts of every tracked ``package.json`` by its folder (root: "")."""
    return {
        str(PurePosixPath(path).parent).removeprefix("."): _scripts_of(text)
        for path, text in texts.items()
        if PurePosixPath(path).name == "package.json" and text is not None
    }


class Scripts:
    """The npm scripts of the repository and which of them start a test runner."""

    def __init__(self, manifests: Mapping[str, Mapping[str, str]]) -> None:
        """Keep the scripts of every manifest by its folder."""
        self._manifests = manifests

    def targets(self, run: NpmRun, folder: str | None) -> list[tuple[str, str]]:
        """Return the (folder, script text) pairs an ``npm run`` reaches."""
        if run.workspaces is None:
            folders = [name for name in self._manifests if name]
        elif run.workspaces:
            folders = list(run.workspaces)
        else:
            folders = [folder] if folder is not None else list(self._manifests)
        return [
            (name, self._manifests[name][run.script])
            for name in folders
            if run.script in self._manifests.get(name, {})
        ]

    def starts_runner(
        self, text: str, folder: str | None, seen: frozenset[str]
    ) -> bool:
        """Whether a script's text starts a test runner, itself or through npm."""
        for tokens in commands(text):
            if runner_call(tokens) is not None:
                return True
            run = npm_run(tokens)
            if run is None:
                continue
            for name, script in self.targets(run, folder):
                key = f"{name}:{run.script}"
                if key not in seen and self.starts_runner(script, name, seen | {key}):
                    return True
        return False


def command_problems(
    source: str, text: str, scripts: Scripts, folder: str | None
) -> list[str]:
    """Return what the commands of one script or step hand a test runner."""
    problems: list[str] = []
    for tokens in commands(text):
        if tokens[:1] == [UNREADABLE]:
            if _MENTIONS_RUNNER.search(tokens[1]):
                problems.append(f"{source}: cannot split `{tokens[1]}` into commands")
            continue
        call = runner_call(tokens)
        if call is not None:
            runner, arguments = call
            problems.extend(
                f"{source}: `{shlex.join(tokens)}` hands {runner} `{argument}`: a test "
                "runner runs as its committed config says (not-run reporter, random order, "
                "coverage); pass none but a config, coverage or the worker count"
                for argument in argument_problems(runner, arguments)
            )
            continue
        run = npm_run(tokens)
        if run is None or not run.forwarded:
            continue
        if any(
            scripts.starts_runner(script, name, frozenset())
            for name, script in scripts.targets(run, folder)
        ):
            problems.append(
                f"{source}: `{shlex.join(tokens)}` forwards {list(run.forwarded)} to "
                f"`{run.script}`, which starts a test runner: its runners take no "
                "arguments from a caller"
            )
    return problems


def run_steps(text: str) -> Iterator[str]:
    """Return the shell text of every ``run:`` of a workflow or action (block scalars too)."""
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        match = _RUN.match(lines[index])
        index += 1
        if match is None:
            continue
        indent, value = len(match.group(1)), match.group(2)
        if not value.startswith(("|", ">")):
            yield value
            continue
        block: list[str] = []
        while index < len(lines) and (
            not lines[index].strip()
            or len(lines[index]) - len(lines[index].lstrip()) > indent
        ):
            block.append(lines[index].strip())
            index += 1
        joiner = " " if value.startswith(">") else "\n"
        yield joiner.join(line for line in block if line)


def problems(texts: Mapping[str, str | None]) -> list[str]:
    """Return every command that hands a test runner an argument ``ALLOWED`` does not name."""
    manifests = manifest_scripts(texts)
    scripts = Scripts(manifests)
    found: list[str] = []
    for folder, entries in sorted(manifests.items()):
        manifest = f"{folder}/package.json" if folder else "package.json"
        for name, text in sorted(entries.items()):
            found.extend(command_problems(f"{manifest} {name}", text, scripts, folder))
    for path, text in sorted(texts.items()):
        if text is not None and WORKFLOWS.fullmatch(path):
            for step in run_steps(text):
                found.extend(command_problems(path, step, scripts, None))
    return found
