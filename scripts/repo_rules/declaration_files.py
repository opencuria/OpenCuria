"""Hand-written TypeScript declaration files: a short, reasoned list.

Every tsconfig skips declaration files (``skipLibCheck``, which the third-party
types need), so an implicit ``any`` in a ``.d.ts`` passes ``noImplicitAny``.
Code and types go into ``.ts`` modules, which tsc checks; a ``.d.ts`` is only
for what a module cannot declare: ambient module shims and global
augmentations. Each tracked ``.d.ts`` is listed here with its reason; a new one
fails until it is reviewed and listed, and an entry without its file fails.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from repo_rules.scope import in_scope


@dataclass(frozen=True)
class Declaration:
    """A hand-written declaration file and why it cannot be a module."""

    path: str
    reason: str


DECLARATIONS: tuple[Declaration, ...] = (
    Declaration(
        "mobile/plugins/xcode.d.ts",
        "ambient module: the xcode package publishes no types",
    ),
    Declaration(
        "mobile/src/ui/nativeIcons.d.ts",
        "ambient module shim: Metro bundles *.xml vector drawables as assets",
    ),
    Declaration(
        "webapp/env.d.ts",
        "global augmentation: Vite's client types, ImportMetaEnv and Window",
    ),
    Declaration(
        "webapp/src/lib/monacoWorker.d.ts",
        "ambient module shim: Vite's ?monaco-worker imports",
    ),
    Declaration(
        "webapp/src/router/routeMeta.d.ts",
        "module augmentation of vue-router's RouteMeta, read by the router types",
    ),
)


def declaration_problems(
    files: Iterable[str], declarations: Iterable[Declaration] = DECLARATIONS
) -> list[str]:
    """Return unlisted hand-written ``.d.ts`` files and stale or unreasoned entries."""
    tracked = {path for path in files if path.endswith(".d.ts") and in_scope(path)}
    listed = {entry.path: entry for entry in declarations}
    return [
        *(
            f"{path}: a hand-written .d.ts is not type-checked (skipLibCheck); move "
            "its code into a .ts module or list it with a reason in "
            "repo_rules.declaration_files"
            for path in sorted(tracked - listed.keys())
        ),
        *(
            f"{path}: listed but not tracked; drop it"
            for path in sorted(listed.keys() - tracked)
        ),
        *(
            f"{path}: a listed declaration file needs a reason"
            for path, entry in sorted(listed.items())
            if not entry.reason.strip()
        ),
    ]
