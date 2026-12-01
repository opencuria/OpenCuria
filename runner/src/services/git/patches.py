"""Diff statistics and unified patch parsing for diff responses."""

from __future__ import annotations

from typing import Any

from .parsing import split_nul_fields
from .protocol import (
    GIT_MAX_DIFF_BYTES,
    GIT_MAX_DIFF_FILES_WITH_PATCH,
    GIT_MAX_DIFF_TOTAL_BYTES,
)


def parse_diff_z(output: str) -> list[dict[str, Any]]:
    """Parse the runner's combined ``--raw --numstat -z`` diff response.

    Consume raw records before statistics, preserving paths that themselves
    resemble metadata. An optional patch follows an extra NUL; commit details
    omit it, while commit suggestions receive bounded per-file patches.
    """
    metadata, _, patch = output.partition("\x00\x00")
    fields = split_nul_fields(metadata)
    entries: dict[str, dict[str, Any]] = {}

    def entry_for(path: str) -> dict[str, Any]:
        """Return the shared file entry for metadata, statistics and patch text."""
        return entries.setdefault(
            path,
            {
                "old_path": path,
                "new_path": path,
                "status": "M",
                "additions": 0,
                "deletions": 0,
                "binary": False,
            },
        )

    index = 0
    while index < len(fields) and fields[index].startswith(":"):
        meta = fields[index][1:].split(" ")
        index += 1
        if len(meta) < 5 or index >= len(fields):
            break
        status = meta[4][:1] or "M"
        old_path = path = fields[index]
        index += 1
        if status in {"R", "C"}:
            if index >= len(fields):
                break
            path = fields[index]
            index += 1
        entry_for(path).update(status=status, old_path=old_path)

    while index < len(fields):
        record = fields[index].split("\t", 2)
        index += 1
        if len(record) != 3:
            continue
        added, deleted, path = record
        added, deleted = added.strip(), deleted.strip()
        old_path = None
        if not path:
            # Rename/copy statistics carry two additional NUL-delimited paths.
            if index + 1 >= len(fields):
                break
            old_path, path = fields[index : index + 2]
            index += 2
            if not old_path:
                continue
        if not path or not all(
            count == "-" or count.isdecimal() for count in (added, deleted)
        ):
            continue
        entry = entry_for(path)
        binary = added == "-" or deleted == "-"
        entry.update(
            additions=0 if binary else int(added),
            deletions=0 if binary else int(deleted),
            binary=binary,
        )
        if old_path and entry["old_path"] == path:
            entry["old_path"] = old_path

    patches = split_patch_per_file(patch)
    with_patch = 0
    budget = GIT_MAX_DIFF_TOTAL_BYTES
    for path in sorted(patches):
        entry = entry_for(path)
        if not patches[path] or with_patch >= GIT_MAX_DIFF_FILES_WITH_PATCH:
            continue
        text = _truncate_text(patches[path])
        size = len(text.encode("utf-8", "ignore"))
        if size > budget:
            continue
        entry["patch"] = text
        budget -= size
        with_patch += 1
    return [entries[path] for path in sorted(entries)]


# --- unified patch parsing ----------------------------------------------------


#: C-style escapes git emits inside double-quoted paths (``core.quotepath``).
_C_QUOTE_ESCAPES = {
    "a": "\a",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
    '"': '"',
    "\\": "\\",
}


def _c_style_unquote(token: str) -> str:
    """Unquote one C-style double-quoted path token, if quoted.

    Plain tokens pass through unchanged.  Quoted octal escapes
    (``\\303\\244`` for non-ASCII bytes) decode via UTF-8; unknown
    escapes keep their literal character.
    """
    if len(token) < 2 or not token.startswith('"') or not token.endswith('"'):
        return token
    body = token[1:-1]
    out: list[str] = []
    raw_bytes = bytearray()
    index = 0

    def _flush() -> None:
        if raw_bytes:
            out.append(bytes(raw_bytes).decode("utf-8", "surrogateescape"))
            raw_bytes.clear()

    while index < len(body):
        char = body[index]
        if char != "\\" or index + 1 >= len(body):
            _flush()
            out.append(char)
            index += 1
            continue
        nxt = body[index + 1]
        if nxt in _C_QUOTE_ESCAPES:
            _flush()
            out.append(_C_QUOTE_ESCAPES[nxt])
            index += 2
        elif nxt.isdigit():
            digits = body[index + 1 : index + 4]
            if len(digits) == 3 and digits.isdigit():
                raw_bytes.append(int(digits, 8) & 0xFF)
                index += 4
            else:  # pragma: no cover - defensive, git always emits 3 digits
                _flush()
                out.append(nxt)
                index += 2
        else:
            _flush()
            out.append(nxt)
            index += 2
    _flush()
    return "".join(out)


def _truncate_text(text: str, limit: int = GIT_MAX_DIFF_BYTES) -> str:
    """Bound patch text before returning it to the commit suggestion service."""
    raw = text.encode("utf-8", "ignore")
    if len(raw) <= limit:
        return text
    return raw[:limit].decode("utf-8", "ignore") + "\n…[truncated]"


def split_patch_per_file(patch: str) -> dict[str, str]:
    """Split a multi-file unified patch into ``{new_path: patch}``.

    Each ``diff --git`` section resolves its ``new_path`` without
    guessing:

    1. ``+++``/``---`` markers (pre-hunk only).  ``+++ b/<path>`` wins;
       when ``+++`` is ``/dev/null`` (deletion) the ``--- a/<path>``
       side is used.  The marker remainder is the whole path: a leading
       ``"`` selects C-style unquoting of the raw quoted token
       (newline/quote/backslash/UTF-8 octal via :func:`_c_style_unquote`),
       otherwise the remainder up to the first ``TAB`` (timestamp
       separator, also covers the trailing-TAB git emits for unquoted
       paths with spaces) is taken verbatim — tabs survive because
       tabbed paths always arrive C-quoted.  The ``a/``/``b/`` prefix
       is stripped afterwards.
    2. Pure rename/copy/mode sections have no markers: ``rename to `` /
       ``copy to `` metadata is used (raw remainder, C-unquoted when
       quoted, no prefix to strip).
    3. Binary (or mode) sections without markers/rename fall back to a
       safely parseable ``diff --git`` header only: exactly two simple
       ``a/… b/…`` tokens or exactly two self-parsed C-quoted tokens.
       Unquoted paths with spaces (3+ tokens) are never split by
       midpoint heuristics and are dropped.

    Unparseable sections are dropped so ``raw``/``numstat`` still supply
    the file/status/binary entry without a misattributed patch.  The
    resolved key equals the ``--raw``/``--numstat -z`` new path (deleted
    files resolve via the ``---`` side to the same key).
    """
    if not patch:
        return {}
    lines = patch.splitlines(keepends=True)
    sections: list[tuple[str, list[str]]] = []
    header_rest: str | None = None
    current: list[str] = []
    for line in lines:
        if line.startswith("diff --git "):
            if header_rest is not None:
                sections.append((header_rest, current))
            header_rest = line[len("diff --git ") :]
            current = [line]
        elif header_rest is not None:
            current.append(line)
    if header_rest is not None:
        sections.append((header_rest, current))
    files: dict[str, str] = {}
    for hdr, sec in sections:
        new_path = _resolve_section_path(hdr, sec)
        if not new_path or new_path == "/dev/null":
            continue
        text = "".join(sec)
        if new_path in files:
            files[new_path] += text
        else:
            files[new_path] = text
    return files


def _extract_quoted_token(text: str) -> str | None:
    """Return the first C-quoted token in *text*, if well-formed.

    *text* must start with ``"``; the closing quote is located honouring
    ``\\`` escapes (``\\"`` does not close, ``\\\\`` skips both).  The
    raw token (including quotes, escapes preserved for
    :func:`_c_style_unquote`) is returned, else ``None``.
    """
    if len(text) < 2 or not text.startswith('"'):
        return None
    index = 1
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == '"':
            return text[: index + 1]
        index += 1
    return None


def _parse_marker_rest(rest: str) -> str | None:
    """Parse one ``---``/``+++`` remainder into a path or ``/dev/null``.

    C-quoted remainders unquote the raw first token directly;
    unquoted remainders take the whole path up to the first ``TAB``
    (timestamp separator).  The ``a/``/``b/`` prefix is stripped.
    Returns ``None`` when malformed.
    """
    line = rest.rstrip("\r\n")
    if not line:
        return None
    if line.startswith('"'):
        token = _extract_quoted_token(line)
        if token is None:
            return None
        path = _c_style_unquote(token)
    else:
        if '"' in line:
            return None
        path = line.split("\t", 1)[0]
        if not path:
            return None
    if path == "/dev/null":
        return "/dev/null"
    if path.startswith("a/") or path.startswith("b/"):
        stripped = path[2:]
        return stripped if stripped else None
    return path


def _parse_rename_rest(rest: str) -> str | None:
    """Parse a ``rename to``/``copy to`` remainder into a repo path."""
    line = rest.rstrip("\r\n")
    if not line:
        return None
    if line.startswith('"'):
        token = _extract_quoted_token(line)
        if token is None:
            return None
        trailing = line[len(token) :]
        if trailing.strip(" \t") != "":
            return None
        path = _c_style_unquote(token)
        return path or None
    if '"' in line:
        return None
    return line or None


def _fallback_from_diff_git_header(rest: str) -> str | None:
    """Safely parse a ``diff --git`` remainder into the new path.

    Only exact cases: two simple ``a/… b/…`` tokens or two self-parsed
    C-quoted tokens.  Anything else (unquoted spaces, mixed quoting,
    trailing garbage) returns ``None`` — never a midpoint guess.
    """
    text = rest.strip()
    if not text:
        return None
    if text.startswith('"'):
        first = _extract_quoted_token(text)
        if first is None:
            return None
        remainder = text[len(first) :].lstrip(" \t")
        if not remainder.startswith('"'):
            return None
        second = _extract_quoted_token(remainder)
        if second is None:
            return None
        if remainder[len(second) :].strip() != "":
            return None
        old = _c_style_unquote(first)
        new = _c_style_unquote(second)
        if not old.startswith("a/") or not new.startswith("b/"):
            return None
        return new[2:] or None
    if '"' in text:
        return None
    parts = text.split(" ")
    if len(parts) != 2:
        return None
    old, new = parts
    if not old.startswith("a/") or not new.startswith("b/"):
        return None
    if len(old) <= 2 or len(new) <= 2:
        return None
    if "\t" in old or "\t" in new:
        return None
    return new[2:]


def _resolve_section_path(header_rest: str, section: list[str]) -> str | None:
    """Resolve one ``diff --git`` section to its new path, if possible."""
    minus_path: str | None = None
    plus_path: str | None = None
    plus_seen = False
    minus_seen = False
    marker_broken = False
    for line in section[1:]:
        if line.startswith("@@ "):
            break
        if line.startswith("--- "):
            minus_seen = True
            if minus_path is None and not marker_broken:
                parsed = _parse_marker_rest(line[len("--- ") :])
                if parsed is not None:
                    minus_path = parsed
                else:
                    marker_broken = True
        elif line.startswith("+++ "):
            plus_seen = True
            if plus_path is None and not marker_broken:
                parsed = _parse_marker_rest(line[len("+++ ") :])
                if parsed is not None:
                    plus_path = parsed
                else:
                    marker_broken = True
    if plus_seen or minus_seen:
        # Markers present: any malformed marker drops the section —
        # a half-valid pair must never reuse the surviving side.
        if marker_broken:
            return None
        if plus_path is not None and plus_path != "/dev/null":
            return plus_path
        if plus_path == "/dev/null":
            if minus_path is not None and minus_path != "/dev/null":
                return minus_path
            return None
        if plus_path is None and minus_path is None:
            pass  # malformed markers: try rename/header below
        else:
            return None
    for line in section[1:]:
        if line.startswith("@@ "):
            break
        if line.startswith("rename to "):
            parsed = _parse_rename_rest(line[len("rename to ") :])
            if parsed is not None:
                return parsed
        elif line.startswith("copy to "):
            parsed = _parse_rename_rest(line[len("copy to ") :])
            if parsed is not None:
                return parsed
    # Binary/mode sections without markers/rename: safe header fallback.
    return _fallback_from_diff_git_header(header_rest)
