"""Every test file of a TypeScript workspace is collected by one of its test runners.

The test layout rule (``test_layout_ts``) accepts ``<Name>[.<aspect>].test.<ext>``
for every script extension, but a runner collects only what its config
includes: Vitest ``test.include``, Jest ``testMatch``, the computer-use
driver's ``unittest discover``. A test file no runner collects passes every
gate without ever running. The globs are read from the committed configs, so a
config change cannot leave this check behind; a config whose globs cannot be
read fails.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field

from repo_rules.repository import matches
from repo_rules.test_layout_ts import is_test, workspace_of

_JVM = re.compile(r"\.(?:kt|java)$")
_LITERAL = re.compile(r"""(['"])(.*?)\1""")
_BRACES = re.compile(r"\{([^{}]*)\}")


@dataclass(frozen=True)
class Runner:
    """A test runner config: the array of test globs under ``key``."""

    config: str
    key: str
    prefix: str = ""


@dataclass(frozen=True)
class Command:
    """A runner started by a package script, which names its test folder."""

    manifest: str
    command: str
    globs: tuple[str, ...] = field(default_factory=tuple)


RUNNERS: Mapping[str, tuple[Runner | Command, ...]] = {
    "webapp": (Runner("webapp/vitest.config.ts", "include"),),
    "mobile": (
        Runner("mobile/vitest.config.ts", "include"),
        Runner("mobile/jest.config.cjs", "testMatch", "<rootDir>/"),
    ),
    "packages/chat-core": (Runner("packages/chat-core/vitest.config.ts", "include"),),
    "packages/client": (Runner("packages/client/vitest.config.ts", "include"),),
    "packages/computer-use": (
        Runner("packages/computer-use/vitest.config.ts", "include"),
        # unittest's default discovery pattern, test*.py directly in the folder.
        Command(
            "packages/computer-use/package.json",
            "unittest discover -s test/native",
            ("test/native/test*.py",),
        ),
    ),
}


def expand_braces(pattern: str) -> list[str]:
    """Return the globs a ``{a,b}`` alternation stands for (every group expanded)."""
    match = _BRACES.search(pattern)
    if match is None:
        return [pattern]
    head, tail = pattern[: match.start()], pattern[match.end() :]
    return [
        expanded
        for option in match.group(1).split(",")
        for expanded in expand_braces(head + option + tail)
    ]


def runner_globs(runner: Runner, text: str) -> list[str]:
    """Return the workspace-relative globs of every ``key: [...]`` array in a config."""
    arrays = re.findall(rf"\b{re.escape(runner.key)}\s*:\s*\[(.*?)\]", text, re.S)
    return [
        expanded.removeprefix(runner.prefix)
        for array in arrays
        for _, literal in _LITERAL.findall(array)
        for expanded in expand_braces(literal)
    ]


def _globs(
    texts: Mapping[str, str | None], workspace: str
) -> tuple[list[str], list[str]]:
    globs: list[str] = []
    problems: list[str] = []
    for runner in RUNNERS[workspace]:
        source = runner.config if isinstance(runner, Runner) else runner.manifest
        text = texts.get(source)
        if isinstance(runner, Runner):
            found = runner_globs(runner, text) if text is not None else []
            what = f"its test globs (`{runner.key}: [...]`)"
        else:
            found = list(runner.globs) if text and runner.command in text else []
            what = f"the command `{runner.command}`"
        if not found:
            problems.append(f"{source}: cannot read {what}")
        globs.extend(found)
    return globs, problems


def _test_files(texts: Mapping[str, str | None]) -> Iterator[tuple[str, str]]:
    for path in sorted(texts):
        workspace = workspace_of(path)
        if workspace in RUNNERS and is_test(path) and not _JVM.search(path):
            yield workspace, path


def problems(texts: Mapping[str, str | None]) -> list[str]:
    """Return the test files no runner of their workspace collects."""
    found: list[str] = []
    globs: dict[str, list[str]] = {}
    for workspace in RUNNERS:
        globs[workspace], unreadable = _globs(texts, workspace)
        found.extend(unreadable)
    for workspace, path in _test_files(texts):
        relative = path[len(workspace) + 1 :]
        if not any(matches(relative, glob) for glob in globs[workspace]):
            found.append(
                f"{path}: no test runner of {workspace} collects it "
                f"(name it after a runner's globs: {', '.join(globs[workspace])})"
            )
    return found
