"""The tracked files of the repository, the input of every rule."""

from __future__ import annotations

import functools
import re
import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def run_program(
    argv: list[str], root: Path = REPO_ROOT
) -> subprocess.CompletedProcess[bytes]:
    """Run a program the rules need (git, jscpd) in *root*; the caller checks the result."""
    return subprocess.run(  # noqa: S603 -- fixed argv of a known program, no shell
        argv, cwd=root, capture_output=True, check=False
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
