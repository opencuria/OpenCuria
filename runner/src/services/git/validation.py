"""Fail-closed validation of repository paths, refs and commit identities."""

from __future__ import annotations

import os
import re
from typing import Any

# Branch names must be single ref path components validated with
# ``git check-ref-format --branch``; anything else is rejected before argv
# construction to keep ``git branch`` argv free of option injection.
_BRANCH_FORBIDDEN_RE = re.compile(r"(?:^|[\\/])\.|\.\.|\s|~|\^|:|\?|\*|\[|@\{|\\\\")
_BRANCH_BAD_CHARS = set(" ~^:?*[]\\")
_GIT_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-/]*$")

# Full and abbreviated commit hashes.
_HASH_RE = re.compile(r"^[0-9a-f]{4,64}$")


#: Max lengths for the commit identity fallback (``-c user.name/email``).
GIT_AUTHOR_NAME_MAX = 255
GIT_AUTHOR_EMAIL_MAX = 320


def validate_author_name(name: str) -> str:
    """Validate a single commit author name fallback before ``-c`` argv use."""
    if not isinstance(name, str):
        raise ValueError("Invalid author identity")
    cleaned = name.strip()
    if not cleaned:
        raise ValueError("author_name must be non-empty")
    if "\x00" in cleaned or "\n" in cleaned or "\r" in cleaned:
        raise ValueError("Invalid author identity")
    if len(cleaned) > GIT_AUTHOR_NAME_MAX:
        raise ValueError("author_name too long (max 255 chars)")
    return cleaned


def validate_author_email(email: str) -> str:
    """Validate a single commit author email fallback before ``-c`` argv use."""
    if not isinstance(email, str):
        raise ValueError("Invalid author identity")
    cleaned = email.strip()
    if not cleaned:
        raise ValueError("author_email must be non-empty")
    if "\x00" in cleaned or "\n" in cleaned or "\r" in cleaned:
        raise ValueError("Invalid author identity")
    if len(cleaned) > GIT_AUTHOR_EMAIL_MAX:
        raise ValueError("author_email too long (max 320 chars)")
    if "@" not in cleaned:
        raise ValueError("Invalid author_email")
    return cleaned


# --- path security ------------------------------------------------------------


def normalize_repo_arg(repo_path: str | None) -> str:
    """Validate that *repo_path* is an absolute path under ``/workspace``.

    Rejects NUL bytes, newlines and relative paths fail-closed.  Returns the
    normalised path.
    """
    raw = repo_path or "/workspace"
    if "\x00" in raw or "\n" in raw or "\r" in raw:
        raise ValueError(f"Invalid repo path: {repo_path!r}")
    candidate = raw.strip() or "/workspace"
    normalized = os.path.normpath(candidate)
    if normalized != "/workspace" and not normalized.startswith("/workspace/"):
        raise ValueError(f"Repo path must be under /workspace: {repo_path!r}")
    return normalized


def parse_single_path_output(output: str) -> str | None:
    """Validate single-line path output from rev-parse/realpath (fail-closed).

    Returns the stripped single path, or None when empty, multiline or
    containing NUL/CR/LF. Used for ``--show-toplevel``/``--absolute-git-dir``/
    ``--git-common-dir`` and ``realpath -m`` outputs.
    """
    if not isinstance(output, str):
        return None
    if "\x00" in output:
        return None
    stripped = output.strip()
    if not stripped:
        return None
    lines = stripped.splitlines()
    if len(lines) != 1:
        return None
    candidate = lines[0].strip()
    if not candidate:
        return None
    if "\x00" in candidate or "\n" in candidate or "\r" in candidate:
        return None
    return candidate


def is_workspace_path(path: str) -> bool:
    """Return True when *path* is /workspace or under it.

    Fail-closed: non-strings, values with NUL/CR/LF, and lexically
    escaping values (``/workspace/../etc``) return False.  The input is
    normalised before the prefix check so ``..`` segments can never
    smuggle an escape past a pure prefix test.
    """
    if not isinstance(path, str):
        return False
    if "\x00" in path or "\n" in path or "\r" in path:
        return False
    normalized = os.path.normpath(path)
    return normalized == "/workspace" or normalized.startswith("/workspace/")


def normalize_relative_path(path: str) -> str:
    """Validate a repo-relative file path (no absolute, no ``..`` escape)."""
    if not isinstance(path, str) or not path:
        raise ValueError("path must be a non-empty string")
    if "\x00" in path or "\n" in path or "\r" in path:
        raise ValueError(f"Invalid path: {path!r}")
    cleaned = path
    if os.path.isabs(cleaned):
        raise ValueError(f"path must be repo-relative: {path!r}")
    normalized = os.path.normpath(cleaned)
    if (
        normalized in {".", ".."}
        or normalized.startswith("../")
        or normalized.startswith("..\\")
    ):
        raise ValueError(f"path escapes repository: {path!r}")
    if normalized.startswith("/"):
        raise ValueError(f"path escapes repository: {path!r}")
    return normalized


def validate_branch_name(name: str, *, field: str = "branch") -> str:
    """Validate a branch name fail-closed (no option injection)."""
    if not isinstance(name, str):
        raise ValueError(f"Invalid {field}: {name!r}")
    cleaned = name.strip()
    if not cleaned or cleaned in {".", ".."} or len(cleaned) > 255:
        raise ValueError(f"Invalid {field}: {name!r}")
    if cleaned.startswith("-") or cleaned.startswith("/") or cleaned.endswith("/"):
        raise ValueError(f"Invalid {field}: {name!r}")
    if "//" in cleaned or ".." in cleaned or "@{" in cleaned:
        raise ValueError(f"Invalid {field}: {name!r}")
    if _BRANCH_FORBIDDEN_RE.search(cleaned):
        raise ValueError(f"Invalid {field}: {name!r}")
    if any(ch in _BRANCH_BAD_CHARS for ch in cleaned):
        raise ValueError(f"Invalid {field}: {name!r}")
    if cleaned.endswith(".lock") or cleaned.endswith(".") or "/." in cleaned:
        raise ValueError(f"Invalid {field}: {name!r}")
    if not _GIT_REF_RE.match(cleaned):
        raise ValueError(f"Invalid {field}: {name!r}")
    return cleaned


def validate_commit_hash(value: str, *, field: str = "commit") -> str:
    """Validate a hex commit hash (full or abbreviated, min 4 chars)."""
    cleaned = (value or "").strip().lower()
    if not _HASH_RE.match(cleaned):
        raise ValueError(f"Invalid {field}: {value!r}")
    return cleaned


def validate_remote_ref(value: str) -> str:
    """Validate a ``remote/branch`` tracking ref (``origin/foo`` format).

    The remote name is the first path segment; the branch part may itself
    be hierarchical (``origin/feat/x``).
    """
    if not isinstance(value, str):
        raise ValueError(f"Invalid remote_ref: {value!r}")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 255:
        raise ValueError(f"Invalid remote_ref: {value!r}")
    if "\x00" in cleaned or "\n" in cleaned or "\r" in cleaned:
        raise ValueError(f"Invalid remote_ref: {value!r}")
    if cleaned.startswith("-") or "/" not in cleaned:
        raise ValueError(f"Invalid remote_ref: {value!r}")
    remote, _, branch_part = cleaned.partition("/")
    if not remote or not branch_part:
        raise ValueError(f"Invalid remote_ref: {value!r}")
    # Remote names are single path components (no "/").
    validate_branch_name(remote, field="remote_ref")
    if "/" in remote:
        raise ValueError(f"Invalid remote_ref: {value!r}")
    # The branch part may be hierarchical (``feat/x``).
    validate_branch_name(branch_part, field="remote_ref")
    return cleaned


#: Stash selector pattern (``stash@{0}`` … ``stash@{n}``).  Strict enough
#: that a validated selector can be appended to git argv as a single
#: element without option injection (``--`` separator used regardless).
_STASH_SELECTOR_RE = re.compile(r"^stash@\{\d{1,9}\}$")


def validate_stash_selector(value: str, *, field: str = "stash") -> str:
    """Validate a stash selector (``stash@{n}``) fail-closed.

    Only the plain ``stash@{n}`` form is accepted — no ranges, no ``@{...}``
    suffixes, no paths.  A validated selector is safe as one argv element;
    callers must still separate it from options with ``--``.
    """
    if not isinstance(value, str):
        raise ValueError(f"Invalid {field}: {value!r}")
    cleaned = value.strip()
    if not _STASH_SELECTOR_RE.match(cleaned):
        raise ValueError(f"Invalid {field}: {value!r}")
    return cleaned


def validate_optional_branch(value: Any, *, field: str = "branch") -> str | None:
    """Validate an optional branch filter (None allowed)."""
    if value is None:
        return None
    return validate_branch_name(str(value), field=field)
