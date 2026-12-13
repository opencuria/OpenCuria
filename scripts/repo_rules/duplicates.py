"""Copy/paste detection: the jscpd configuration cannot be weakened quietly.

``npm run lint:dupes`` runs ``repo_rules.clones``, which runs jscpd twice from
the repository root and fails on any clone that is not an import list on both
sides: ``.jscpd.json`` checks production code with clones from 50 tokens,
``.jscpd.tests.json`` checks the test files with clones from 100 tokens.
This rule keeps both files and the npm script to the architecture spec:

* the formats are python, typescript, tsx, vue, kotlin and swift, and
  TypeScript is one language: clones across .ts/.mts/.cts and .tsx count
  (``crossFormats``);
* both runs skip exactly the out-of-scope list of ``scope.py`` (generated and
  vendored files, migrations, the lockfile); the production run also skips
  ``TEST_FILES``, which the test run scans, so every file is in one run;
* every option is pinned; options that hide clones (code-level ignore
  patterns, skipped or isolated directories, size limits) are not allowed;
* inline ``jscpd:ignore-*`` markers, which hide the code between them, are
  never allowed in a file jscpd scans.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from pathlib import Path, PurePosixPath
from typing import cast

from repo_rules.repository import REPO_ROOT
from repo_rules.scope import OUT_OF_SCOPE

PRODUCTION_CONFIG = ".jscpd.json"
TESTS_CONFIG = ".jscpd.tests.json"
NPM_SCRIPT = "lint:dupes"

FORMATS = ("python", "typescript", "tsx", "vue", "kotlin", "swift")
#: jscpd compares tokens within a format; this group compares across formats.
CROSS_FORMATS = "typescript,tsx"
SCANNED_SUFFIXES = frozenset({
    ".py", ".pyi", ".ts", ".mts", ".cts", ".tsx", ".vue", ".kt", ".kts", ".swift",
})  # fmt: skip

# Test files of every project: Python test packages and conftest modules,
# Vitest/Jest files, fixtures and mocks, the Kotlin unit tests (src/test).
TEST_FILES = (
    "**/tests/**",
    "**/test/**",
    "**/test-mocks/**",
    "**/conftest.py",
    "**/test_*.py",
    "**/*.test.ts",
    "**/*.test.tsx",
    "**/*.fixtures.ts",
    "**/*.fixtures.tsx",
    "**/testUtils.ts",
    "**/testUtils.tsx",
    "**/test-vite.config.ts",
)

# Options that only change how results are shown.
PRESENTATION_KEYS = frozenset({"reporters", "noTips", "silent", "output", "reportName"})

_MARKER = re.compile(r"jscpd:ignore-(?:start|end)")


def _common(min_tokens: int) -> dict[str, object]:
    return {
        "format": list(FORMATS),
        "crossFormats": CROSS_FORMATS,
        "minTokens": min_tokens,
        "minLines": 5,
        "mode": "mild",
        "threshold": 0,
        "exitCode": 1,
        "gitignore": True,
    }


def expected_production(out_of_scope: Iterable[str]) -> dict[str, object]:
    """Return the pinned options of the production run."""
    return {**_common(50), "ignore": [*out_of_scope, *TEST_FILES]}


def expected_tests(out_of_scope: Iterable[str]) -> dict[str, object]:
    """Return the pinned options of the test run."""
    tests = ",".join(glob.removeprefix("**/") for glob in TEST_FILES)
    return {**_common(100), "pattern": f"**/{{{tests}}}", "ignore": list(out_of_scope)}


def config_problems(
    name: str, config: Mapping[str, object], expected: Mapping[str, object]
) -> list[str]:
    """Return every option of a jscpd configuration that differs from the spec."""
    problems = [
        f"{name}: {key} must be {value!r}, not {config.get(key)!r}"
        for key, value in expected.items()
        if config.get(key) != value
    ]
    problems.extend(
        f"{name}: option {key!r} is not allowed; it can hide clones"
        for key in sorted(set(config) - set(expected) - PRESENTATION_KEYS)
    )
    return problems


#: The npm script; repo_rules.clones runs both configurations.
NPM_COMMAND = "cd scripts && python3 -m repo_rules.clones"


def script_problems(scripts: Mapping[str, object]) -> list[str]:
    """Return a problem unless the npm script runs the clone gate."""
    if scripts.get(NPM_SCRIPT) == NPM_COMMAND:
        return []
    return [f"package.json: {NPM_SCRIPT} must be {NPM_COMMAND!r}"]


def is_scanned(path: str) -> bool:
    """Return whether jscpd reads a path's file type."""
    return PurePosixPath(path).suffix in SCANNED_SUFFIXES


def ignore_markers(path: str, text: str) -> list[str]:
    """Return one problem per line that carries a jscpd ignore marker."""
    return [
        f"{path}:{number}: jscpd ignore markers are not allowed; extract the "
        "shared code instead"
        for number, line in enumerate(text.splitlines(), start=1)
        if _MARKER.search(line)
    ]


def _load(path: Path) -> dict[str, object]:
    data: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        message = f"{path.name}: expected a JSON object"
        raise TypeError(message)
    return {
        str(key): value for key, value in cast("dict[object, object]", data).items()
    }


def repository_problems(root: Path = REPO_ROOT) -> list[str]:
    """Check the committed jscpd configurations and the npm script."""
    out_of_scope = [entry.pattern for entry in OUT_OF_SCOPE]
    scripts = _load(root / "package.json").get("scripts")
    return [
        *config_problems(
            PRODUCTION_CONFIG,
            _load(root / PRODUCTION_CONFIG),
            expected_production(out_of_scope),
        ),
        *config_problems(
            TESTS_CONFIG, _load(root / TESTS_CONFIG), expected_tests(out_of_scope)
        ),
        *script_problems(
            cast("dict[str, object]", scripts) if isinstance(scripts, dict) else {}
        ),
    ]
