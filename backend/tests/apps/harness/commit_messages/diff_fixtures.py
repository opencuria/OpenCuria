"""Runner working diff entries for the commit message tests."""

from __future__ import annotations

from typing import Any


def diff_file(path: str, *lines: tuple[str, str], status: str = "M") -> dict[str, Any]:
    """Return one changed file with a unified patch of *lines*."""
    patch = "\n".join(
        {"context": " ", "add": "+", "del": "-"}[kind] + text for kind, text in lines
    )
    return {
        "old_path": path,
        "new_path": path,
        "status": status,
        "additions": sum(1 for kind, _ in lines if kind == "add"),
        "deletions": sum(1 for kind, _ in lines if kind == "del"),
        "binary": False,
        "patch": "@@ -1,2 +1,2 @@\n" + patch if lines else "",
    }


STAGED = diff_file(
    "src/auth.py",
    ("context", "def login():"),
    ("del", "  return 1"),
    ("add", "  return 2"),
)
UNSTAGED = diff_file("README.md", ("add", "Docs"))
