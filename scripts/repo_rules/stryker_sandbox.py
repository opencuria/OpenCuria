"""The root files every Stryker sandbox gets (``SHARED_FILES``).

Each Stryker run copies only the files ``stryker.shared.mjs`` lists into its
sandbox, and the Vitest configs load ``vitest.shared.ts`` there. A root module
those files import that the list leaves out breaks only the nightly mutation
run, so every relative import of a listed module, followed through the modules
it reaches, must be listed too.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Mapping

STRYKER_SHARED = "stryker.shared.mjs"
_LIST = re.compile(r"\bconst SHARED_FILES = \[(?P<body>[^\]]*)\]")
_STRING = re.compile(r"""["']([^"'\n]+)["']""")
_IMPORT = re.compile(r"""(?:\bfrom|^\s*import)\s*["'](\.{1,2}/[^"']+)["']""", re.M)
_MODULES = (".ts", ".mts", ".js", ".mjs")


def shared_files(text: str) -> list[str]:
    """Return the paths of the ``SHARED_FILES`` array of ``stryker.shared.mjs``."""
    match = _LIST.search(text)
    return _STRING.findall(match.group("body")) if match else []


def _imports(path: str, text: str, texts: Mapping[str, str | None]) -> list[str]:
    """Return the tracked modules *path* imports by a relative specifier."""
    found: list[str] = []
    for specifier in _IMPORT.findall(text):
        base = posixpath.normpath(posixpath.join(posixpath.dirname(path), specifier))
        candidates = [base, *(base + suffix for suffix in _MODULES)]
        found.append(next((c for c in candidates if texts.get(c) is not None), base))
    return found


def sandbox_problems(texts: Mapping[str, str | None]) -> list[str]:
    """Return what the shared Stryker sandbox lacks or lists in vain.

    *texts* maps tracked repository paths to their contents.
    """
    text = texts.get(STRYKER_SHARED)
    if text is None:
        return [f"{STRYKER_SHARED} is missing"]
    listed = shared_files(text)
    if not listed:
        return [f"{STRYKER_SHARED}: no SHARED_FILES array"]
    problems = [
        f"{STRYKER_SHARED}: SHARED_FILES names {path}, which is not tracked"
        for path in listed
        if texts.get(path) is None
    ]
    queue = [path for path in listed if path.endswith(_MODULES)]
    seen = set(queue)
    while queue:
        path = queue.pop(0)
        for target in _imports(path, texts.get(path) or "", texts):
            if target not in listed:
                problems.append(
                    f"{STRYKER_SHARED}: {path} imports {target}; add it to "
                    "SHARED_FILES (the sandbox has only the listed files)"
                )
            if target not in seen:
                seen.add(target)
                queue.append(target)
    return problems
