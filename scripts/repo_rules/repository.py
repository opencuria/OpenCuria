"""The tracked files of the repository, the input of every rule."""

from __future__ import annotations

import ast
import functools
import re
import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def run_program(
    argv: list[str],
    root: Path = REPO_ROOT,
    stdin: bytes | None = None,
    *,
    shown: bool = False,
    seconds: float | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run a program scripts/ needs (git, jscpd, gh) in *root* with *stdin*.

    With *shown* its output goes to the log while it runs instead of into the
    result. The caller checks the result.

    Raises:
        subprocess.TimeoutExpired: It was still running after *seconds*; it is not
            any more.
    """
    return subprocess.run(  # noqa: S603 -- fixed argv of a known program, no shell
        argv,
        cwd=root,
        input=stdin,
        capture_output=not shown,
        check=False,
        timeout=seconds,
    )


def tracked_files(root: Path = REPO_ROOT) -> list[str]:
    """Return the repository-relative POSIX paths git tracks that exist on disk."""
    git = shutil.which("git")
    if git is None:
        message = "git is required to list the tracked files"
        raise RuntimeError(message)
    result = run_program([git, "ls-files", "-z"], root)
    if result.returncode != 0:
        message = f"git ls-files failed: {result.stderr.decode('utf-8', 'replace')}"
        raise RuntimeError(message)
    paths = [path for path in result.stdout.decode("utf-8").split("\0") if path]
    return sorted(path for path in paths if (root / path).is_file())


def read_text(path: Path) -> str | None:
    """Return a file's text, or None for binary or non-UTF-8 content."""
    data = path.read_bytes()
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def count_lines(text: str) -> int:
    """Return the number of lines as ``wc -l`` counts them, plus an unterminated one."""
    if not text:
        return 0
    return text.count("\n") + (0 if text.endswith("\n") else 1)


@functools.cache
def _glob_regex(pattern: str) -> re.Pattern[str]:
    """Translate a path glob: ``*`` and ``?`` stay in one segment, ``**`` spans any."""
    parts: list[str] = []
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            parts.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            parts.append(".*")
            index += 2
        elif pattern[index] == "*":
            parts.append("[^/]*")
            index += 1
        elif pattern[index] == "?":
            parts.append("[^/]")
            index += 1
        elif pattern[index] == "[" and "]" in pattern[index + 1 :]:
            end = pattern.index("]", index + 1)
            body = pattern[index + 1 : end].replace("\\", "\\\\")
            parts.append("[^" + body[1:] + "]" if body.startswith("!") else f"[{body}]")
            index = end + 1
        else:
            parts.append(re.escape(pattern[index]))
            index += 1
    return re.compile("".join(parts) + r"\Z")


def matches(path: str, pattern: str) -> bool:
    """Return whether a repository path matches a glob (``**/`` spans directories)."""
    return _glob_regex(pattern).match(path) is not None


def _is_constant_return(statement: ast.stmt) -> bool:
    return isinstance(statement, ast.Return) and (
        statement.value is None or isinstance(statement.value, ast.Constant)
    )


def _is_abstract_raise(statement: ast.stmt) -> bool:
    if not isinstance(statement, ast.Raise) or statement.exc is None:
        return False
    error = statement.exc
    if isinstance(error, ast.Call):
        error = error.func
    return isinstance(error, ast.Name) and error.id == "NotImplementedError"


def python_body_has_logic(body: list[ast.stmt]) -> bool:
    """Return whether a Python function body is more than a declaration.

    Docstrings, ``...``, ``pass``, ``raise NotImplementedError`` and a single
    return of a constant declare an interface; anything else is logic. Both
    test layout rules judge Python modules with it.
    """
    statements = [
        statement
        for statement in body
        if not (
            isinstance(statement, ast.Expr)
            and isinstance(statement.value, ast.Constant)
        )
    ]
    if len(statements) != 1:
        return len(statements) > 1
    only = statements[0]
    return not (
        isinstance(only, ast.Pass)
        or _is_constant_return(only)
        or _is_abstract_raise(only)
    )
