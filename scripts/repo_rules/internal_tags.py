"""TypeScript modules keep no exports that knip is told to skip.

``knip`` (``npm run lint:dead``) reports unused exports, but reads tags from
every comment before an export (knip 6.50 ``typescript/visitors/jsdoc.js``:
block comments of any style and line comments that start their line; a tag is
``@`` and a word anywhere in the comment) and skips:

- ``@public``, ``@beta`` and ``@alias`` in every run (``isAlwaysIgnored``), so
  an unused export with one of them is never reported. They fail here in every
  script source of a workspace or of the repository root, tests included.
- ``@internal`` in the ``--production`` run: knip reads it as "exported for
  tests". Tests reach a module through what production uses, or the code moves
  to a module of its own that production imports, so this tag belongs only in
  test files and shared test code (the helper names of
  ``test_layout_ts.HELPERS``) and fails in any other source.

Generated and vendored sources (``scope``) are left out.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from repo_rules import scope, test_layout_ts

_SOURCE = re.compile(r"\.(?:ts|tsx|mts|cts|vue|js|jsx|mjs|cjs)$")
#: The comments knip reads tags from (a superset: also comment-like text in
#: strings, which never holds these tags in our code).
_COMMENT = re.compile(r"/\*.*?\*/|^[ \t]*//[^\n]*", re.DOTALL | re.MULTILINE)
_ALWAYS_SKIPPED = re.compile(r"@(?:public|beta|alias)(?![A-Za-z0-9_])")
_INTERNAL = re.compile(r"@internal(?![A-Za-z0-9_])")
_ALWAYS_ADVICE = (
    "hides an export from every knip run (@public, @beta and @alias are always "
    "skipped); export only what other modules use"
)
_INTERNAL_ADVICE = (
    "@internal hides an export for tests from knip --production; test through "
    "what production uses or move the code to a module production imports"
)


def is_source(path: str) -> bool:
    """Whether *path* is a script source we write and knip lints."""
    linted = "/" not in path or test_layout_ts.workspace_of(path) is not None
    return linted and scope.in_scope(path) and _SOURCE.search(path) is not None


def is_production_source(path: str) -> bool:
    """Whether *path* is a script source we write, knip lints and no test code."""
    return (
        is_source(path)
        and not test_layout_ts.is_test(path)
        and not test_layout_ts.is_helper(path)
    )


def tag_problems(texts: Mapping[str, str | None]) -> list[str]:
    """Return ``path:line`` of every comment tag that hides an export from knip."""
    problems: list[str] = []
    for path, text in sorted(texts.items()):
        if text is None or not is_source(path):
            continue
        rules: list[tuple[re.Pattern[str], str | None]] = [(_ALWAYS_SKIPPED, None)]
        if is_production_source(path):
            rules.append((_INTERNAL, _INTERNAL_ADVICE))
        found: list[tuple[int, str]] = []
        for comment in _COMMENT.finditer(text):
            for pattern, advice in rules:
                for tag in pattern.finditer(comment.group()):
                    line = text.count("\n", 0, comment.start() + tag.start()) + 1
                    found.append((line, advice or f"{tag.group()} {_ALWAYS_ADVICE}"))
        problems.extend(f"{path}:{line}: {advice}" for line, advice in sorted(found))
    return problems
