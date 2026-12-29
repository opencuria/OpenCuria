"""Generated and vendored files: the one list of files our rules do not judge.

The word ban and the suppression budget skip these files; the file size budget
accepts an oversized file of this list only through its own exception list.
Every entry must match at least one tracked file, so the list cannot go stale.

Generated contract modules are listed per output directory instead of a
``**/generated/**`` glob: a hand-written folder named ``generated`` stays in
scope. The TypeScript tools skip the same folders: ``generated.ts`` lists the
generated output folders that hold TypeScript (ESLint, knip and coverage take
it from there) and ``.prettierignore`` names each. Single generated files
(``*.generated.ts``) are written to pass the linters and stay checked.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from repo_rules.repository import matches


@dataclass(frozen=True)
class ScopeEntry:
    """A glob of tracked files we do not write by hand."""

    pattern: str
    kind: str  # "generated" or "vendored"
    reason: str


KINDS = frozenset({"generated", "vendored"})

OUT_OF_SCOPE: tuple[ScopeEntry, ...] = (
    ScopeEntry(
        "package-lock.json",
        "generated",
        "npm lockfile, written by npm install.",
    ),
    ScopeEntry(
        "**/migrations/[0-9][0-9][0-9][0-9]_*.py",
        "generated",
        "Django migrations, written by makemigrations; applied history is immutable.",
    ),
    ScopeEntry(
        "mobile/src/components/fileIconSvgs.generated.ts",
        "generated",
        "Written by mobile/scripts/generate-file-icons.mjs.",
    ),
    ScopeEntry(
        "mobile/src/tools/files/highlights.generated.ts",
        "generated",
        "Written by the highlights generator from @pierre/highlights.",
    ),
    ScopeEntry(
        "mobile/modules/opencuria-highlights/cpp/generated/**",
        "generated",
        "Tables generated from the highlights grammar.",
    ),
    ScopeEntry(
        "backend/apps/mobile_apps/runtime.json",
        "generated",
        "Written by mobile/scripts/sync-app-runtime.mjs.",
    ),
    ScopeEntry(
        "backend/apps/runners/realtime/*_client.json",
        "generated",
        "Viewer client manifests written by scripts/kasmvnc_client_manifest.py.",
    ),
    ScopeEntry(
        "contracts/openapi.json",
        "generated",
        "REST contract exported by `python manage.py export_openapi` (backend).",
    ),
    ScopeEntry(
        "contracts/push/proxy.schema.json",
        "generated",
        "Push proxy contract written by `python -m push_proxy.contract` (push-proxy).",
    ),
    ScopeEntry(
        "backend/common/generated/**",
        "generated",
        "Realtime contract modules written by scripts/contracts/realtime.py.",
    ),
    ScopeEntry(
        "runner/src/generated/**",
        "generated",
        "Realtime contract modules written by scripts/contracts/realtime.py.",
    ),
    ScopeEntry(
        "packages/chat-core/src/generated/**",
        "generated",
        "Client contract types written by scripts/contracts from contracts/.",
    ),
    ScopeEntry(
        "runner/src/runtime/assets/**",
        "generated",
        "Built runtime artifacts (packages/computer-use pack.py, noVNC) and notices.",
    ),
    ScopeEntry(
        "mobile/modules/*/Vendor/**",
        "vendored",
        "Native libraries kept as upstream ships them (libghostty, wasm2c, simde).",
    ),
    ScopeEntry(
        "packages/computer-use/third_party/**",
        "vendored",
        "Third-party license texts shipped with the computer-use runtime.",
    ),
    ScopeEntry(
        "webapp/src/assets/file-icons/**",
        "vendored",
        "material-icon-theme SVG icons (MIT), copied as published.",
    ),
    ScopeEntry(
        "backend/apps/plugins/bundled/skills/**",
        "vendored",
        "Agent Skills folders of the plugin catalog, copied with their licenses at "
        "pinned commits by `manage.py sync_mcp_catalog` (files end in .vendored).",
    ),
)


def scope_entry(path: str) -> ScopeEntry | None:
    """Return the entry that puts a path out of scope, if any."""
    return next((entry for entry in OUT_OF_SCOPE if matches(path, entry.pattern)), None)


def in_scope(path: str) -> bool:
    """Return whether our rules judge a path (it is neither generated nor vendored)."""
    return scope_entry(path) is None


def scope_problems(
    files: Iterable[str], entries: Iterable[ScopeEntry] = OUT_OF_SCOPE
) -> list[str]:
    """Return entries without a known kind or reason, or matching no tracked file."""
    paths = list(files)
    problems: list[str] = []
    for entry in entries:
        if entry.kind not in KINDS:
            problems.append(f"{entry.pattern}: unknown kind {entry.kind!r}")
        if not entry.reason.strip():
            problems.append(f"{entry.pattern}: an out-of-scope entry needs a reason")
        if not any(matches(path, entry.pattern) for path in paths):
            problems.append(f"{entry.pattern}: stale entry, it matches no tracked file")
    return problems


TYPESCRIPT_LIST = "generated.ts"
PRETTIER_IGNORE = ".prettierignore"
_TYPESCRIPT = re.compile(r"\.[cm]?tsx?$")
_SOURCES = re.compile(r"GENERATED_SOURCES[^=]*=\s*\[(?P<body>[^\]]*)\]")
_STRING = re.compile(r"""["']([^"']+)["']""")


def typescript_generated_problems(texts: Mapping[str, str | None]) -> list[str]:
    """Return how the TypeScript tools' generated folders differ from this list."""
    expected = {
        entry.pattern
        for entry in OUT_OF_SCOPE
        if entry.kind == "generated"
        and entry.pattern.endswith("/**")
        and any(
            _TYPESCRIPT.search(path) and matches(path, entry.pattern) for path in texts
        )
    }
    source = texts.get(TYPESCRIPT_LIST) or ""
    match = _SOURCES.search(source)
    listed = set[str](_STRING.findall(match.group("body"))) if match else set[str]()
    ignored = {
        line.strip()
        for line in (texts.get(PRETTIER_IGNORE) or "").splitlines()
        if "generated" in line and not line.lstrip().startswith("#")
    }
    folders = {pattern.removesuffix("**") for pattern in expected}
    return [
        *(
            f"{TYPESCRIPT_LIST}: GENERATED_SOURCES lacks {p}"
            for p in sorted(expected - listed)
        ),
        *(
            f"{TYPESCRIPT_LIST}: {p} is not a generated entry of scope.py"
            for p in sorted(listed - expected)
        ),
        *(f"{PRETTIER_IGNORE}: add {p}" for p in sorted(folders - ignored)),
        *(
            f"{PRETTIER_IGNORE}: {p} is not a generated folder of scope.py"
            for p in sorted(ignored - folders)
        ),
    ]
