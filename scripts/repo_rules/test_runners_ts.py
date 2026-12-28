"""Every test file of a TypeScript workspace is collected by one of its test runners.

The test layout rule (``test_layout_ts``) accepts ``<Name>[.<aspect>].test.<ext>``
for every script extension, but a runner collects only what its config
includes and does not exclude: Vitest ``test.include`` minus ``test.exclude``
(Vitest's default list unless the config sets one), each Jest project's
``testMatch`` minus its ``testPathIgnorePatterns`` and
``modulePathIgnorePatterns`` (jest-expo's list unless the project sets one),
the computer-use driver's ``unittest discover``. A test file no runner
collects passes every gate without ever running. The globs are read from the
committed configs, so a config change cannot leave this check behind; a config
whose globs cannot be read fails. Exclusions err on the side of leaving a file
out: every ``exclude`` array outside a Vitest coverage block and
every ignore array outside a Jest project apply on top of the defaults.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import cast

from repo_rules.repository import matches
from repo_rules.test_layout_ts import is_test, workspace_of

_JVM = re.compile(r"\.(?:kt|java)$")
_LITERAL = re.compile(r"""(['"])(.*?)\1""")
_BRACES = re.compile(r"\{([^{}]*)\}")
#: A JavaScript string: quoted (escapes resolved) or ``String.raw`...```.
_STRING = re.compile(r"""(['"])((?:\\.|(?!\1)[^\\\n])*)\1|String\.raw`([^`]*)`""")
_JS_ESCAPES = {"n": "\n", "t": "\t", "r": "\r"}

LOCKFILE = "package-lock.json"
#: The settings every Vitest config spreads into its ``test`` options.
VITEST_SHARED = "vitest.shared.ts"
#: The Vitest version whose default ``test.exclude`` is copied below
#: (vitest/dist/chunks/defaults.*.js ``defaultExclude``); an upgrade fails until
#: the list is checked again.
VITEST_VERSION = "4.1.12"
VITEST_DEFAULT_EXCLUDE = ("**/node_modules/**", "**/.git/**")
#: jest-expo's ``testPathIgnorePatterns`` (config/getPlatformPreset.js), which
#: covers Jest's default ``/node_modules/``.
JEST_DEFAULT_IGNORE = ("/node_modules/", "/__rsc_tests__/")
_JEST_IGNORE_KEYS = ("testPathIgnorePatterns", "modulePathIgnorePatterns")
#: Jest matches its ignore patterns against absolute paths; the checkout's.
_CHECKOUT = "/checkout/"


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


@dataclass(frozen=True)
class Collector:
    """What one runner (or Jest project) collects: its globs minus exclusions."""

    globs: tuple[str, ...]
    excluded: tuple[str, ...] = ()
    ignored: tuple[str, ...] = ()

    def collects(self, workspace: str, relative: str) -> bool:
        """Whether a file (``relative`` to ``workspace``) is one of its tests."""
        return any(matches(relative, glob) for glob in self.globs) and (
            self.dropped_by(workspace, relative) is None
        )

    def dropped_by(self, workspace: str, relative: str) -> str | None:
        """Return the exclusion that leaves a file out, if any."""
        for glob in self.excluded:
            if matches(relative, glob):
                return glob
        absolute = f"{_CHECKOUT}{workspace}/{relative}"
        root = re.escape(f"{_CHECKOUT}{workspace}")
        for pattern in self.ignored:
            if re.search(pattern.replace("<rootDir>", root), absolute):
                return pattern
        return None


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


def _skip_string(text: str, index: int) -> int:
    """Return the index after the string literal that starts at ``index``."""
    quote, end = text[index], index + 1
    while end < len(text) and text[end] != quote:
        end += 2 if text[end] == "\\" else 1
    return end + 1


def _arrays(key: str, text: str) -> list[str]:
    """Return the source of every ``key: [...]`` array (strings may hold brackets)."""
    arrays: list[str] = []
    for found in re.finditer(rf"\b{re.escape(key)}\s*:\s*\[", text):
        index, depth = found.end(), 1
        while index < len(text) and depth:
            if text[index] in "'\"`":
                index = _skip_string(text, index)
                continue
            depth += {"[": 1, "]": -1}.get(text[index], 0)
            index += 1
        arrays.append(text[found.end() : index - 1])
    return arrays


def runner_globs(runner: Runner, text: str) -> list[str]:
    """Return the workspace-relative globs of every ``key: [...]`` array in a config."""
    return [
        expanded.removeprefix(runner.prefix)
        for array in _arrays(runner.key, text)
        for _, literal in _LITERAL.findall(array)
        for expanded in expand_braces(literal)
    ]


def js_strings(array: str) -> list[str]:
    """Return the values of the string literals in a JavaScript array's source."""
    values: list[str] = []
    for match in _STRING.finditer(array):
        if match.group(3) is not None:
            values.append(match.group(3))
        else:
            values.append(
                re.sub(
                    r"\\(.)",
                    lambda escape: _JS_ESCAPES.get(escape[1], escape[1]),
                    match.group(2),
                )
            )
    return values


def _without_coverage(text: str) -> str:
    """Coverage globs select measured sources, independently of test collection."""
    for start, end in object_spans(text):
        if re.search(r"\bcoverage\s*:\s*$", text[:start]):
            text = text[:start] + " " * (end - start) + text[end:]
    return text


def vitest_excludes(text: str) -> list[str]:
    """Return Vitest's default exclude and every ``exclude`` glob of a config."""
    return [
        expanded
        for glob in [
            *VITEST_DEFAULT_EXCLUDE,
            *js_strings("\n".join(_arrays("exclude", text))),
        ]
        for expanded in expand_braces(glob)
    ]


def object_spans(text: str) -> list[tuple[int, int]]:
    """Return the ``{...}`` spans of JavaScript source, strings and comments skipped."""
    spans: list[tuple[int, int]] = []
    opened: list[int] = []
    index = 0
    while index < len(text):
        char = text[index]
        if char in "'\"`":
            index = _skip_string(text, index)
            continue
        if text.startswith("//", index) or text.startswith("/*", index):
            closer = "\n" if text[index + 1] == "/" else "*/"
            end = text.find(closer, index + 2)
            index = len(text) if end < 0 else end + len(closer)
            continue
        if char == "{":
            opened.append(index)
        elif char == "}" and opened:
            spans.append((opened.pop(), index + 1))
        index += 1
    return spans


def jest_collectors(runner: Runner, text: str) -> list[Collector]:
    """Return one collector per Jest (project) config object with test globs."""
    spans = object_spans(text)
    projects: list[tuple[int, int]] = []
    for key in re.finditer(rf"\b{re.escape(runner.key)}\s*:", text):
        inner = [span for span in spans if span[0] < key.start() < span[1]]
        if inner:
            projects.append(max(inner, key=lambda span: span[0]))
    outside = text
    for start, end in sorted(set(projects), reverse=True):
        outside = outside[:start] + outside[end:]
    shared = [
        js_strings(array)
        for key in _JEST_IGNORE_KEYS
        for array in _arrays(key, outside)
    ]
    collectors: list[Collector] = []
    for start, end in sorted(set(projects)):
        project = text[start:end]
        own = [
            js_strings(array)
            for key in _JEST_IGNORE_KEYS
            for array in _arrays(key, project)
        ]
        ignored = [item for group in [*own, *shared] for item in group]
        if not _arrays("testPathIgnorePatterns", project):
            ignored.extend(JEST_DEFAULT_IGNORE)
        collectors.append(
            Collector(tuple(runner_globs(runner, project)), ignored=tuple(ignored))
        )
    return collectors


def _is_regex(pattern: str) -> bool:
    try:
        re.compile(pattern)
    except re.error:
        return False
    return True


def _readable(collector: Collector) -> bool:
    return bool(collector.globs) and all(map(_is_regex, collector.ignored))


def _collectors(runner: Runner, text: str, shared: str) -> list[Collector]:
    if runner.key == "testMatch":
        return jest_collectors(runner, text)
    globs = runner_globs(runner, _without_coverage(text))
    excluded = vitest_excludes(_without_coverage(f"{text}\n{shared}"))
    return [Collector(tuple(globs), tuple(excluded))] if globs else []


def _workspace_collectors(
    texts: Mapping[str, str | None], workspace: str
) -> tuple[list[Collector], list[str]]:
    collectors: list[Collector] = []
    problems: list[str] = []
    for runner in RUNNERS[workspace]:
        source = runner.config if isinstance(runner, Runner) else runner.manifest
        text = texts.get(source)
        if isinstance(runner, Runner):
            shared = texts.get(VITEST_SHARED) or ""
            found = _collectors(runner, text, shared) if text is not None else []
            what = f"its test globs (`{runner.key}: [...]`) and exclusions"
        else:
            found = [Collector(runner.globs)] if text and runner.command in text else []
            what = f"the command `{runner.command}`"
        if not found or not all(_readable(collector) for collector in found):
            problems.append(f"{source}: cannot read {what}")
            continue
        collectors.extend(found)
    return collectors, problems


def _test_files(texts: Mapping[str, str | None]) -> Iterator[tuple[str, str]]:
    for path in sorted(texts):
        workspace = workspace_of(path)
        if (
            workspace is not None
            and workspace in RUNNERS
            and is_test(path)
            and not _JVM.search(path)
        ):
            yield workspace, path


def _locked_version(lockfile: str | None, package: str) -> object:
    try:
        lock: object = json.loads(lockfile or "")
    except ValueError:
        return None
    for key in ("packages", f"node_modules/{package}", "version"):
        if not isinstance(lock, dict):
            return None
        lock = cast("dict[str, object]", lock).get(key)
    return lock


def version_problems(texts: Mapping[str, str | None]) -> list[str]:
    """Return a problem when the locked Vitest is not the one the defaults come from."""
    version = _locked_version(texts.get(LOCKFILE), "vitest")
    if version == VITEST_VERSION:
        return []
    return [
        (
            f"{LOCKFILE}: vitest is {version}, VITEST_DEFAULT_EXCLUDE is Vitest "
            f"{VITEST_VERSION}'s; copy the new defaultExclude and update both"
        )
    ]


def _not_collected(workspace: str, path: str, collectors: Sequence[Collector]) -> str:
    relative = path[len(workspace) + 1 :]
    drops = [
        f"`{drop}` excludes it"
        for collector in collectors
        if any(matches(relative, glob) for glob in collector.globs)
        and (drop := collector.dropped_by(workspace, relative)) is not None
    ]
    if drops:
        return f"{path}: no test runner of {workspace} collects it ({'; '.join(drops)})"
    globs = ", ".join(glob for collector in collectors for glob in collector.globs)
    return (
        f"{path}: no test runner of {workspace} collects it "
        f"(name it after a runner's globs: {globs})"
    )


def problems(texts: Mapping[str, str | None]) -> list[str]:
    """Return the test files no runner of their workspace collects."""
    found: list[str] = version_problems(texts)
    collectors: dict[str, list[Collector]] = {}
    for workspace in RUNNERS:
        collectors[workspace], unreadable = _workspace_collectors(texts, workspace)
        found.extend(unreadable)
    for workspace, path in _test_files(texts):
        relative = path[len(workspace) + 1 :]
        if not any(c.collects(workspace, relative) for c in collectors[workspace]):
            found.append(_not_collected(workspace, path, collectors[workspace]))
    return found
