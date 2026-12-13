"""Prettier checks every script file of the root, the workspaces and scripts/.

``npm run format:check`` names its files by glob in the root package.json; a
script extension the globs leave out (``.mts``, ``.cts``, ``.jsx``) is never
format-checked although ESLint and tsc take it. The globs must cover every
script suffix the repository rules know (``suppressions.SCRIPT_SUFFIXES``),
the workspaces' styles too, and ``npm run format`` writes the same files.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import cast

from repo_rules.suppressions import SCRIPT_SUFFIXES

# Root files, and every file of the TypeScript workspaces and scripts/ (the
# contract generators).
ROOT_GLOB = "*"
WORKSPACES_GLOB = "{webapp,mobile,packages,scripts}/**/*"
STYLE_SUFFIXES = frozenset({".css"})

_GLOB = re.compile(r"""["']([^"']+)\.\{([\w,]+)\}["']""")


def globbed_suffixes(command: str) -> dict[str, frozenset[str]]:
    """Return the suffixes each ``<prefix>.{a,b}`` glob of a command names."""
    found: dict[str, set[str]] = {}
    for prefix, names in _GLOB.findall(command):
        found.setdefault(prefix, set()).update(f".{name}" for name in names.split(","))
    return {prefix: frozenset(names) for prefix, names in found.items()}


def problems(package_json: str) -> list[str]:
    """Return what the Prettier scripts of the root package.json leave out."""
    data: object = json.loads(package_json)
    scripts = cast("dict[str, object]", data).get("scripts", {})
    if not isinstance(scripts, Mapping):
        return ["package.json: no scripts"]
    commands = cast("Mapping[str, object]", scripts)
    check = str(commands.get("format:check", ""))
    found: list[str] = []
    if "prettier --check" not in check:
        found.append("package.json: format:check does not run `prettier --check`")
    globs = globbed_suffixes(check)
    wanted = {
        ROOT_GLOB: SCRIPT_SUFFIXES,
        WORKSPACES_GLOB: SCRIPT_SUFFIXES | STYLE_SUFFIXES,
    }
    for prefix, suffixes in wanted.items():
        missing = sorted(suffixes - globs.get(prefix, frozenset()))
        if missing:
            found.append(
                f"package.json: format:check leaves {', '.join(missing)} "
                f"out of {prefix}.{{...}}"
            )
    if globbed_suffixes(str(commands.get("format", ""))) != globs:
        found.append("package.json: format and format:check name different files")
    return found
