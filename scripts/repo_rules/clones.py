"""Copy/paste gate: jscpd with the pinned configurations, import lists excepted.

``npm run lint:dupes`` runs :func:`main`. jscpd scans with ``.jscpd.json``
(production code, clones from 50 tokens) and ``.jscpd.tests.json`` (tests,
from 100 tokens); ``duplicates.py`` keeps both files to the spec. Every clone
fails the run unless both of its fragments consist only of import statements,
blank lines and comments: a module's import list cannot be extracted into
shared code, so two modules with the same imports are not duplicated logic.
One other line in either fragment keeps the clone.

The gate fails closed: a report without its clone list or statistics fails, and
so does a run that read less than ``SCANNED_SHARE`` of the tracked lines of a
format in its scope (jscpd skips files below the token minimum and counts Vue
blocks by their languages, so the share is not 1).
"""

from __future__ import annotations

import ast
import json
import re
import sys
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TypeGuard, cast

from repo_rules.duplicates import PRODUCTION_CONFIG, TEST_FILES, TESTS_CONFIG
from repo_rules.repository import (
    REPO_ROOT,
    count_lines,
    matches,
    read_text,
    run_program,
    tracked_files,
)

JSCPD = Path("node_modules", ".bin", "jscpd")
REPORT = "jscpd-report.json"

_PYTHON = frozenset({".py", ".pyi"})
_SCRIPT = frozenset({".ts", ".tsx", ".mts", ".cts", ".vue", ".js", ".mjs", ".cjs"})
_NATIVE = frozenset({".kt", ".kts", ".swift"})

# An import declaration, not the expressions `import(...)` and `import.meta`.
_TS_IMPORT_START = re.compile(r"^import\b(?!\s*[.(])")
_TS_IMPORT_END = re.compile(
    r"""(?:\bfrom\s*|^import\s*)(['"])[^'"]+\1\s*;?\s*$"""
    r"""|\brequire\(\s*(['"])[^'"]+\2\s*\)\s*;?\s*$"""
)
_NATIVE_IMPORT = re.compile(r"^(?:@\w+\s+)?(?:import|package)\s+\S")

#: The file suffixes of each format the runs scan.
FORMAT_SUFFIXES: Mapping[str, tuple[str, ...]] = {
    "python": (".py", ".pyi"),
    "typescript": (".ts", ".mts", ".cts"),
    "tsx": (".tsx",),
    "vue": (".vue",),
    "kotlin": (".kt", ".kts"),
    "swift": (".swift",),
}
#: The least share of a format's tracked lines in scope a run must have read.
SCANNED_SHARE = 0.9


@dataclass(frozen=True)
class Fragment:
    """One side of a clone: a file and its first and last line."""

    path: str
    start: int
    end: int


@dataclass(frozen=True)
class Clone:
    """A clone jscpd reported."""

    format: str
    tokens: int
    first: Fragment
    second: Fragment

    def describe(self) -> str:
        """Return the clone as one readable line."""
        a, b = self.first, self.second
        return (
            f"{self.format}, {self.tokens} tokens: {a.path}:{a.start}-{a.end} = "
            f"{b.path}:{b.start}-{b.end}"
        )


def _python_import_lines(text: str) -> frozenset[int]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return frozenset()
    lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            lines.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
        elif _is_type_checking_imports(node):
            lines.add(node.lineno)
    return frozenset(lines)


def _is_type_checking_imports(node: ast.AST) -> TypeGuard[ast.If]:
    """Return whether *node* is ``if TYPE_CHECKING:`` with only imports inside."""
    if not isinstance(node, ast.If) or node.orelse:
        return False
    test = node.test
    name = test.attr if isinstance(test, ast.Attribute) else getattr(test, "id", None)
    return name == "TYPE_CHECKING" and all(
        isinstance(statement, (ast.Import, ast.ImportFrom)) for statement in node.body
    )


def _script_import_lines(text: str) -> frozenset[int]:
    """Return the lines of import declarations (Prettier-formatted sources)."""
    lines: set[int] = set()
    open_statement = False
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not open_statement and not _TS_IMPORT_START.match(line):
            continue
        lines.add(number)
        open_statement = not _TS_IMPORT_END.search(line)
    return frozenset(lines)


def _native_import_lines(text: str) -> frozenset[int]:
    return frozenset(
        number
        for number, line in enumerate(text.splitlines(), start=1)
        if _NATIVE_IMPORT.match(line.strip())
    )


def import_lines(path: str, text: str) -> frozenset[int]:
    """Return the line numbers that belong to import statements of a source file."""
    suffix = PurePosixPath(path).suffix
    if suffix in _PYTHON:
        return _python_import_lines(text)
    if suffix in _SCRIPT:
        return _script_import_lines(text)
    if suffix in _NATIVE:
        return _native_import_lines(text)
    return frozenset()


def _is_neutral(path: str, line: str) -> bool:
    """Return whether a line is blank or a whole-line comment."""
    stripped = line.strip()
    if not stripped:
        return True
    if PurePosixPath(path).suffix in _PYTHON:
        return stripped.startswith("#")
    return stripped.startswith(("//", "/*", "*", "*/"))


def import_only(fragment: Fragment, text: str) -> bool:
    """Return whether a fragment holds imports and nothing but blanks and comments."""
    imports = import_lines(fragment.path, text)
    lines = text.splitlines()
    numbers = range(fragment.start, fragment.end + 1)
    if not any(number in imports for number in numbers):
        return False
    return all(
        number in imports
        or (number <= len(lines) and _is_neutral(fragment.path, lines[number - 1]))
        for number in numbers
    )


@dataclass(frozen=True)
class Report:
    """What a jscpd run found and how many lines of each format it read."""

    clones: list[Clone]
    lines: Mapping[str, int]


def _table(value: object, name: str) -> dict[str, object]:
    if not isinstance(value, dict):
        message = f"jscpd report: {name} is missing or not an object"
        raise TypeError(message)
    return cast("dict[str, object]", value)


def parse_report(report: Mapping[str, object]) -> Report:
    """Return the clones of a jscpd JSON report and the lines it read per format.

    Raises ``TypeError`` for a report without its clone list or statistics.
    """
    duplicates = report.get("duplicates")
    if not isinstance(duplicates, list):
        message = "jscpd report: duplicates is missing or not a list"
        raise TypeError(message)
    statistics = _table(report.get("statistics"), "statistics")
    formats = _table(statistics.get("formats"), "statistics.formats")
    lines = {
        name: _int(_table(value, f"statistics.formats.{name}").get("lines"))
        for name, value in formats.items()
    }
    clones: list[Clone] = []
    for raw in cast("list[object]", duplicates):
        entry = cast("dict[str, object]", raw) if isinstance(raw, dict) else {}
        clones.append(
            Clone(
                format=str(entry.get("format", "")),
                tokens=_int(entry.get("tokens")),
                first=_fragment(entry.get("firstFile")),
                second=_fragment(entry.get("secondFile")),
            )
        )
    return Report(clones, lines)


def _int(value: object) -> int:
    return value if isinstance(value, int) else 0


def _fragment(raw: object) -> Fragment:
    data = cast("dict[str, object]", raw) if isinstance(raw, dict) else {}
    return Fragment(
        path=str(data.get("name", "")),
        start=_int(data.get("start")),
        end=_int(data.get("end")),
    )


def real_clones(clones: Iterable[Clone], root: Path = REPO_ROOT) -> list[Clone]:
    """Return the clones that are not import lists on both sides."""

    def read(path: str) -> str:
        return (root / path).read_text(encoding="utf-8")

    return [
        clone
        for clone in clones
        if not (
            import_only(clone.first, read(clone.first.path))
            and import_only(clone.second, read(clone.second.path))
        )
    ]


def in_scope(config: str, path: str, ignore: Iterable[str]) -> bool:
    """Return whether a run with *config* and its *ignore* globs reads *path*."""
    if any(matches(path, glob) for glob in ignore):
        return False
    return config != TESTS_CONFIG or any(matches(path, glob) for glob in TEST_FILES)


def expected_lines(
    config: str, ignore: Iterable[str], texts: Mapping[str, str | None]
) -> dict[str, int]:
    """Return the tracked lines per format that a run with *config* must read."""
    ignored = list(ignore)
    lines = dict.fromkeys(FORMAT_SUFFIXES, 0)
    for path, text in texts.items():
        name = next((n for n, s in FORMAT_SUFFIXES.items() if path.endswith(s)), None)
        if name is not None and text is not None and in_scope(config, path, ignored):
            lines[name] += count_lines(text)
    return lines


def scan_problems(
    config: str, scanned: Mapping[str, int], expected: Mapping[str, int]
) -> list[str]:
    """Return a problem per format of which the run read too few lines."""
    return [
        f"{config}: jscpd read {scanned.get(name, 0)} of the {lines} tracked "
        f"{name} lines in its scope; it no longer scans what the configuration names"
        for name, lines in expected.items()
        if lines and scanned.get(name, 0) < SCANNED_SHARE * lines
    ]


def run_jscpd(config: str, root: Path = REPO_ROOT) -> Report:
    """Run jscpd with one committed configuration and return its report."""
    with tempfile.TemporaryDirectory() as output:
        argv = [str(root / JSCPD), "--config", config, "--reporters", "json"]
        result = run_program([*argv, "--output", output, "."], root)
        report_path = Path(output) / REPORT
        if result.returncode not in {0, 1} or not report_path.exists():
            output_text = (result.stdout + result.stderr).decode("utf-8", "replace")
            message = f"jscpd --config {config} failed:\n{output_text}"
            raise RuntimeError(message)
        report: object = json.loads(report_path.read_text(encoding="utf-8"))
    return parse_report(_table(report, "the report"))


def _ignore(config: str, root: Path) -> list[str]:
    data: object = json.loads((root / config).read_text(encoding="utf-8"))
    ignore = _table(data, config).get("ignore", [])
    return [str(glob) for glob in cast("list[object]", ignore)]


def main(root: Path = REPO_ROOT) -> int:
    """Run both jscpd configurations; return 1 if any real clone is left."""
    texts = {path: read_text(root / path) for path in tracked_files(root)}
    failed = False
    for config in (PRODUCTION_CONFIG, TESTS_CONFIG):
        report = run_jscpd(config, root)
        expected = expected_lines(config, _ignore(config, root), texts)
        problems = scan_problems(config, report.lines, expected)
        real = real_clones(report.clones, root)
        for line in [*problems, *(f"clone ({config}) {c.describe()}" for c in real)]:
            sys.stdout.write(f"{line}\n")
        sys.stdout.write(
            f"{config}: {len(real)} clones, "
            f"{len(report.clones) - len(real)} import lists skipped\n"
        )
        failed = failed or bool(real) or bool(problems)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
