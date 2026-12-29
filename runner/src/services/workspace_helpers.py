"""Shared path validation, credential scripts, and keyed locks for the runner."""

from __future__ import annotations

import asyncio
import os
import re
import shlex
from collections.abc import Hashable
from typing import Generic, TypeVar

KeyT = TypeVar("KeyT", bound=Hashable)


def sanitize_path(path: str) -> str:
    """Ensure *path* is under ``/workspace`` and prevent traversal."""
    normalized = os.path.normpath(path)
    if normalized != "/workspace" and not normalized.startswith("/workspace/"):
        raise ValueError(f"Path must be under /workspace: {path}")
    return normalized


def sanitize_exec_workdir(path: str) -> str:
    """Normalize an exec working directory (not sandboxed to /workspace)."""
    raw_input = path or ""
    if "\x00" in raw_input or "\n" in raw_input:
        raise ValueError(f"Invalid workdir: {path}")
    raw = raw_input.strip() or "/workspace"
    candidate = raw if os.path.isabs(raw) else f"/workspace/{raw}"
    normalized = os.path.normpath(candidate)
    if not os.path.isabs(normalized):
        raise ValueError(f"Invalid workdir: {path}")
    return normalized


def credential_path_helpers(
    *,
    credential_environment: str = "/etc/environment",
    credential_environment_start: str = "# OPENCURIA_CREDENTIALS_START",
    credential_environment_end: str = "# OPENCURIA_CREDENTIALS_END",
) -> list[str]:
    """Return shell helper functions used by inject and remove scripts."""
    return [
        'opencuria_credential_home="${HOME:-/root}"',
        "opencuria_resolve_credential_path() {",
        '  raw_path="$1"',
        "  tilde_prefix='~/'",
        "  home_prefix='${HOME}/'",
        (
            '  if [ "$raw_path" = "~" ] || [ "$raw_path" = "${HOME}" ] '
            '|| [ "$raw_path" = "${opencuria_credential_home}" ]; then'
        ),
        '    printf "%s\\n" "$opencuria_credential_home"',
        "    return",
        "  fi",
        '  if [ "${raw_path#"$tilde_prefix"}" != "$raw_path" ]; then',
        (
            '    printf "%s/%s\\n" "$opencuria_credential_home" '
            '"${raw_path#"$tilde_prefix"}"'
        ),
        "    return",
        "  fi",
        '  if [ "${raw_path#"$home_prefix"}" != "$raw_path" ]; then',
        (
            '    printf "%s/%s\\n" "$opencuria_credential_home" '
            '"${raw_path#"$home_prefix"}"'
        ),
        "    return",
        "  fi",
        '  if [ "${raw_path#/}" != "$raw_path" ]; then',
        '    printf "%s\\n" "$raw_path"',
        "    return",
        "  fi",
        '  printf "%s/%s\\n" "$opencuria_credential_home" "$raw_path"',
        "}",
        "opencuria_strip_environment_block() {",
        f"  env_file={shlex.quote(credential_environment)}",
        '  if [ ! -f "$env_file" ]; then',
        "    return",
        "  fi",
        "  tmp_env=$(mktemp)",
        (
            f"  awk '/{credential_environment_start}/{{skip=1}} "
            f"/{credential_environment_end}/{{skip=0; next}} !skip' "
            '"$env_file" > "$tmp_env" || true'
        ),
        '  cat "$tmp_env" > "$env_file"',
        '  rm -f "$tmp_env"',
        "}",
    ]


class KeyedLockMap(Generic[KeyT]):
    """Get-or-create never-evict keyed lock map.

    Encapsulates the guard+dict pattern used by the background / git /
    desktop ``_..._lock`` factories: repeated lookups for the same key
    return the identical lock object, and entries are never evicted (a
    drop in the release/wait window would hand a third caller a
    different lock object and silently break serialisation).

    """

    def __init__(self) -> None:
        self._locks: dict[KeyT, asyncio.Lock] = {}
        self._guard = asyncio.Lock()

    async def get(self, key: KeyT) -> asyncio.Lock:
        """Return the lock for *key*, creating it on first use."""
        async with self._guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = asyncio.Lock()
                self._locks[key] = lock
            return lock


class KeyedSlots(Generic[KeyT]):
    """One semaphore of *size* per key, never evicted (see :class:`KeyedLockMap`).

    Keyed by workspace or guest, a guest that holds its slots by answering slowly
    keeps no other one waiting.
    """

    def __init__(self, size: int) -> None:
        self._size = size
        self._slots: dict[KeyT, asyncio.Semaphore] = {}

    def of(self, key: KeyT) -> asyncio.Semaphore:
        """Return the semaphore of *key*, creating it on first use."""
        return self._slots.setdefault(key, asyncio.Semaphore(self._size))


_TOKEN_RE = re.compile(
    r"(?i)(ghp_[A-Za-z0-9_]+|gho_[A-Za-z0-9_]+|ghs_[A-Za-z0-9_]+|"
    r"github_pat_[A-Za-z0-9_]+|glpat-[A-Za-z0-9_-]+|x-access-token:[^@\s]+)"
)
# Userinfo (user or user:secret) of any URL scheme, keeping host and path for
# diagnostics. ``[^/@\s]+`` excluding ``/`` keeps the host when the secret
# itself contains ``@`` (``user:p@ss@host``); the second pass drops the rest.
_USERINFO_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/@\s]+@")
_REMAINING_USERINFO_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://\*\*\*@)[^/@\s]+@")


def redact_credentials(text: str) -> str:
    """Return *text* with URL userinfo and known token formats replaced."""
    if not text:
        return ""
    redacted = _TOKEN_RE.sub("***", text)
    redacted = _USERINFO_RE.sub(r"\1***@", redacted)
    return _REMAINING_USERINFO_RE.sub(r"\1", redacted)
