"""Production TypeScript modules keep no exports for their tests.

``knip --production`` (``npm run lint:dead``) reports exports that no
production module uses, but skips every export whose JSDoc carries
``@internal``: knip reads the tag as "exported for tests". Tests reach a
module through what production uses, or the code moves to a module of its own
that production imports, so the tag belongs only in test files and shared test
code (the helper names of ``test_layout_ts.HELPERS``). In any other script
source of a workspace or of the repository root it fails here, unless the
source is generated or vendored (``scope``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from repo_rules import scope, test_layout_ts

_SOURCE = re.compile(r"\.(?:ts|tsx|mts|cts|vue|js|jsx|mjs|cjs)$")
_DOC = re.compile(r"/\*\*.*?\*/", re.DOTALL)
_TAG = re.compile(r"@internal\b")
_ADVICE = (
    "@internal hides an export for tests from knip --production; test through "
    "what production uses or move the code to a module production imports"
)


def is_production_source(path: str) -> bool:
    """Whether *path* is a script source we write, knip lints and no test code."""
    linted = "/" not in path or test_layout_ts.workspace_of(path) is not None
    return (
        linted
        and scope.in_scope(path)
        and _SOURCE.search(path) is not None
        and not test_layout_ts.is_test(path)
        and not test_layout_ts.is_helper(path)
    )


def tag_problems(texts: Mapping[str, str | None]) -> list[str]:
    """Return ``path:line`` of every ``@internal`` JSDoc tag in production code."""
    problems: list[str] = []
    for path, text in sorted(texts.items()):
        if text is None or not is_production_source(path):
            continue
        for doc in _DOC.finditer(text):
            for tag in _TAG.finditer(doc.group()):
                line = text.count("\n", 0, doc.start() + tag.start()) + 1
                problems.append(f"{path}:{line}: {_ADVICE}")
    return problems
