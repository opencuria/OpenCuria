"""Suppression budget: every checker suppression is rule-specific, explained and counted.

Same-line format, a rule (where the tool has rules) and a reason after ``--``::

    # noqa: S603 -- fixed argv, no shell
    # pyright: ignore[reportPrivateUsage] -- reason
    # pragma: no cover -- reason
    // eslint-disable-next-line no-console -- reason   (also /* */ and <!-- -->)
    // @ts-expect-error -- reason
    /* istanbul ignore next -- reason */   (likewise c8, v8 and node:coverage)

A directive counts in every comment form its tool honors (``/** @ts-ignore */``
silences TypeScript too). Coverage hints count anywhere in a line: Vitest's
remapper finds ``<name> ignore start``/``stop`` by a text search, so a string
holding one hides lines from coverage like a comment does.

Always violations: ``# type: ignore``, file-wide ``# ruff: noqa`` /
``# flake8: noqa``, Pyright file comments that weaken checking
(``# pyright: basic``, ``# pyright: reportX=false``), ``@ts-ignore`` and
``@ts-nocheck``.

Each project has a committed budget file ``budgets/<project>.json`` with the
exact count per kind (kinds with no suppression are left out). A count above
its budget fails; a count below fails too, until the budget is lowered, so the
budget only shrinks.
"""

from __future__ import annotations

import io
import json
import re
import tokenize
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import cast

BUDGET_DIR = Path(__file__).resolve().parent / "budgets"

# Longest prefix wins; everything else belongs to "root".
PROJECTS = (
    "backend",
    "runner",
    "push-proxy",
    "webapp",
    "mobile",
    "packages/chat-core",
    "packages/client",
    "packages/computer-use",
    "scripts",
)
ROOT_PROJECT = "root"

PYTHON_SUFFIXES = frozenset({".py", ".pyi"})
SCRIPT_SUFFIXES = frozenset({".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".vue"})  # fmt: skip

BUDGETED_KINDS = (
    "noqa",
    "pyright-ignore",
    "pragma-no-cover",
    "eslint-disable",
    "ts-expect-error",
    "istanbul-ignore",
    "c8-ignore",
    "v8-ignore",
    "node-coverage-ignore",
)
FORBIDDEN_KINDS = (
    "type-ignore",
    "file-noqa",
    "pyright-file-config",
    "ts-ignore",
    "ts-nocheck",
)

_REASON = r"\s+--\s+\S.*"
_RULE = r"@?[A-Za-z][\w-]*(?:/[\w-]+)*"  # S603, reportFoo, @scope/rule, vue/no-v-html

# Python comment directives: kind, how a directive starts, its valid form.
_PYTHON_DIRECTIVES = (
    ("type-ignore", re.compile(r"#\s*type:\s*ignore\b"), None),
    ("file-noqa", re.compile(r"#\s*(?:ruff|flake8)\s*:\s*noqa\b", re.IGNORECASE), None),
    (
        "pyright-file-config",
        re.compile(r"#\s*pyright:\s*(?:basic\b|standard\b|report\w+\s*=)"),
        None,
    ),
    (
        "pyright-ignore",
        re.compile(r"#\s*pyright:\s*ignore\b"),
        re.compile(rf"#\s*pyright:\s*ignore\[{_RULE}(?:\s*,\s*{_RULE})*\]{_REASON}"),
    ),
    (
        "noqa",
        re.compile(r"#\s*noqa\b", re.IGNORECASE),
        re.compile(rf"#\s*noqa:\s*[A-Z]+[0-9]+(?:\s*,\s*[A-Z]+[0-9]+)*{_REASON}"),
    ),
    (
        "pragma-no-cover",
        re.compile(r"#\s*pragma:?\s*no\s*cover\b", re.IGNORECASE),
        re.compile(rf"#\s*pragma:\s*no cover{_REASON}"),
    ),
)

# Script comment directives (TS, JS, Vue); a directive must open its comment
# (`/** @ts-ignore */` is a TypeScript directive as well).
_OPEN = r"(?://|/\*+|<!--)\s*"


def _coverage_hint(
    kind: str, name: str
) -> tuple[str, re.Pattern[str], re.Pattern[str]]:
    """Return a coverage hint: found in any comment, start/stop outside one too."""
    return (
        kind,
        re.compile(rf"(?:{_OPEN})?(?<![\w:]){name}\s+ignore\b"),
        re.compile(_OPEN + rf"{name} ignore \w+(?: \d+)?" + _REASON),
    )


_SCRIPT_DIRECTIVES = (
    ("ts-ignore", re.compile(_OPEN + r"@ts-ignore\b"), None),
    ("ts-nocheck", re.compile(_OPEN + r"@ts-nocheck\b"), None),
    (
        "ts-expect-error",
        re.compile(_OPEN + r"@ts-expect-error\b"),
        re.compile(_OPEN + r"@ts-expect-error(?::|\s+--)?\s+\w.*"),
    ),
    (
        "eslint-disable",
        re.compile(_OPEN + r"eslint-disable(?:-next-line|-line)?(?![\w-])"),
        re.compile(
            _OPEN
            + rf"eslint-disable(?:-next-line|-line)?\s+{_RULE}(?:\s*,\s*{_RULE})*"
            + _REASON
        ),
    ),
    _coverage_hint("istanbul-ignore", "istanbul"),
    _coverage_hint("c8-ignore", "c8"),
    _coverage_hint("v8-ignore", "v8"),
    _coverage_hint("node-coverage-ignore", "node:coverage"),
)


@dataclass(frozen=True)
class Suppression:
    """One suppression comment and whether it follows the format."""

    path: str
    line: int
    kind: str
    text: str
    valid: bool

    def __str__(self) -> str:
        """Format the suppression like a compiler diagnostic."""
        if self.kind in FORBIDDEN_KINDS:
            problem = "never allowed"
        else:
            problem = "needs a rule and a reason: `<directive> <rule> -- <reason>`"
        return f"{self.path}:{self.line}: {self.kind} {problem}: {self.text.strip()}"


def project_of(path: str) -> str:
    """Return the project a repository path belongs to."""
    owners = [p for p in PROJECTS if path == p or path.startswith(p + "/")]
    return max(owners, key=len, default=ROOT_PROJECT)


def is_scanned(path: str) -> bool:
    """Return whether suppressions are looked for in a path's file type."""
    suffix = PurePosixPath(path).suffix
    return suffix in PYTHON_SUFFIXES or suffix in SCRIPT_SUFFIXES


def _python_comments(text: str) -> Iterator[tuple[int, str]]:
    """Yield (line, comment) for each comment; string contents are not comments."""
    try:
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if token.type == tokenize.COMMENT:
                yield token.start[0], token.string
    except (tokenize.TokenError, SyntaxError):
        # Unparsable files: fall back to every "#" that starts a directive.
        for number, line in enumerate(text.splitlines(), start=1):
            if "#" in line:
                yield number, line[line.index("#") :]


def _segments(comment: str, starts: Iterable[re.Pattern[str]]) -> Iterator[str]:
    """Split a comment into one segment per directive (``# a  # noqa: X``)."""
    positions = sorted({m.start() for rx in starts for m in rx.finditer(comment)})
    for index, start in enumerate(positions):
        end = positions[index + 1] if index + 1 < len(positions) else len(comment)
        yield comment[start:end].rstrip()


def scan_python(path: str, text: str) -> list[Suppression]:
    """Return the suppressions in the comments of a Python file."""
    found: list[Suppression] = []
    starts = [start for _, start, _ in _PYTHON_DIRECTIVES]
    for number, comment in _python_comments(text):
        for segment in _segments(comment, starts):
            for kind, start, valid in _PYTHON_DIRECTIVES:
                if start.match(segment):
                    ok = valid is not None and valid.fullmatch(segment) is not None
                    found.append(Suppression(path, number, kind, segment, ok))
                    break
    return found


def scan_script(path: str, text: str) -> list[Suppression]:
    """Return the suppressions in the comments of a TS, JS or Vue file."""
    found: list[Suppression] = []
    for number, line in enumerate(text.splitlines(), start=1):
        for kind, start, valid in _SCRIPT_DIRECTIVES:
            for match in start.finditer(line):
                segment = re.split(r"\*/|-->", line[match.start() :], maxsplit=1)[0]
                segment = segment.rstrip()
                ok = valid is not None and valid.fullmatch(segment) is not None
                found.append(Suppression(path, number, kind, segment, ok))
    return found


def scan(path: str, text: str) -> list[Suppression]:
    """Return the suppressions of any scanned file type."""
    if PurePosixPath(path).suffix in PYTHON_SUFFIXES:
        return scan_python(path, text)
    return scan_script(path, text)


def count_by_project(suppressions: Iterable[Suppression]) -> dict[str, Counter[str]]:
    """Count budgeted suppressions per project and kind."""
    counts: dict[str, Counter[str]] = {}
    for item in suppressions:
        if item.kind in BUDGETED_KINDS:
            counts.setdefault(project_of(item.path), Counter())[item.kind] += 1
    return counts


def budget_path(project: str, budget_dir: Path = BUDGET_DIR) -> Path:
    """Return the budget file of a project."""
    return budget_dir / f"{project.replace('/', '-')}.json"


def load_budgets(budget_dir: Path = BUDGET_DIR) -> dict[str, dict[str, int]]:
    """Read every committed budget file, keyed by file stem."""
    return {
        path.stem: _parse_budget(path.name, path.read_text(encoding="utf-8"))
        for path in sorted(budget_dir.glob("*.json"))
    }


def _parse_budget(name: str, text: str) -> dict[str, int]:
    data: object = json.loads(text)
    if not isinstance(data, dict):
        message = f"{name}: a budget file maps kinds to counts"
        raise TypeError(message)
    budget: dict[str, int] = {}
    for kind, count in cast("dict[object, object]", data).items():
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            message = f"{name}: the budget of {kind!r} must be a count, not {count!r}"
            raise TypeError(message)
        budget[str(kind)] = count
    return budget


def check_budgets(
    counts: Mapping[str, Counter[str]],
    budgets: Mapping[str, Mapping[str, int]],
    projects: Iterable[str],
) -> list[str]:
    """Compare counts with the committed budgets; both directions fail.

    ``projects`` are the projects that have scanned files; each needs a budget
    file (``{}`` when it has no suppressions). ``budgets`` is keyed by file stem.
    """
    problems: list[str] = []
    expected = {budget_path(p).stem: p for p in projects}
    problems.extend(
        f"budgets/{stem}.json: no such project with code files"
        for stem in sorted(set(budgets) - set(expected))
    )
    for stem, project in sorted(expected.items()):
        if stem not in budgets:
            problems.append(f"budgets/{stem}.json: missing budget file for {project}")
            continue
        budget = budgets[stem]
        actual = counts.get(project, Counter())
        problems.extend(
            f"budgets/{stem}.json: unknown kind {kind!r}"
            for kind in sorted(set(budget) - set(BUDGETED_KINDS))
        )
        for kind in BUDGETED_KINDS:
            allowed, used = budget.get(kind, 0), actual.get(kind, 0)
            if used > allowed:
                problems.append(
                    f"{project}: {used} {kind} suppressions, budget {allowed}: fix the "
                    "code instead of suppressing"
                )
            elif used < allowed:
                problems.append(
                    f"{project}: {used} {kind} suppressions, budget {allowed}: lower "
                    f"the budget in budgets/{stem}.json to {used}"
                )
    return problems


def format_budget(counts: Counter[str]) -> str:
    """Render a project's budget file content from its current counts."""
    ordered = {kind: counts[kind] for kind in BUDGETED_KINDS if counts.get(kind)}
    return json.dumps(ordered, indent=2) + "\n"
