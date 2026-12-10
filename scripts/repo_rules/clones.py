"""Copy/paste gate: jscpd with the pinned configurations, import lists excepted.

``npm run lint:dupes`` runs :func:`main`. jscpd scans with ``.jscpd.json``
(production code, clones from 50 tokens) and ``.jscpd.tests.json`` (tests,
from 100 tokens); ``duplicates.py`` keeps both files to the spec. Every clone
fails the run unless both of its fragments consist only of import statements,
blank lines and comments: a module's import list cannot be extracted into
shared code, so two modules with the same imports are not duplicated logic.
One other line in either fragment keeps the clone.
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

from repo_rules.duplicates import PRODUCTION_CONFIG, TESTS_CONFIG
from repo_rules.repository import REPO_ROOT, run_program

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


def parse_report(report: Mapping[str, object]) -> list[Clone]:
    """Return the clones of a jscpd JSON report."""
    clones: list[Clone] = []
    duplicates = report.get("duplicates")
    if not isinstance(duplicates, list):
        return clones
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
    return clones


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


def run_jscpd(config: str, root: Path = REPO_ROOT) -> list[Clone]:
    """Run jscpd with one committed configuration and return its clones."""
    with tempfile.TemporaryDirectory() as output:
        argv = [str(root / JSCPD), "--config", config, "--reporters", "json"]
        result = run_program([*argv, "--output", output, "."], root)
        report_path = Path(output) / REPORT
        if result.returncode not in {0, 1} or not report_path.exists():
            output_text = (result.stdout + result.stderr).decode("utf-8", "replace")
            message = f"jscpd --config {config} failed:\n{output_text}"
            raise RuntimeError(message)
        report: object = json.loads(report_path.read_text(encoding="utf-8"))
    data = cast("dict[str, object]", report) if isinstance(report, dict) else {}
    return parse_report(data)


def main() -> int:
    """Run both jscpd configurations; return 1 if any real clone is left."""
    failed = False
    for config in (PRODUCTION_CONFIG, TESTS_CONFIG):
        clones = run_jscpd(config)
        real = real_clones(clones)
        for clone in real:
            sys.stdout.write(f"clone ({config}) {clone.describe()}\n")
        sys.stdout.write(
            f"{config}: {len(real)} clones, "
            f"{len(clones) - len(real)} import lists skipped\n"
        )
        failed = failed or bool(real)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
