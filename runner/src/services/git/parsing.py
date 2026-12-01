"""Parsers for porcelain status, log, ref and discovery output."""

from __future__ import annotations

import contextlib
import re
from typing import Any

from .protocol import FIELD_SEP, GIT_DISCOVERY_MAX_REPOS, RECORD_SEP
from .validation import validate_stash_selector

#: Exact ``--``-safe single-path working-tree file state.
_CONFLICT_XY = frozenset({"DD", "AU", "UD", "UA", "DU", "AA", "UU"})


# --- porcelain v2 -z status parsing -------------------------------------------


def _split_nul(output: str) -> list[str]:
    """Split ``-z`` git output on NUL, tolerating str transport."""
    if not output:
        return []
    # Runtime exec returns str; embedded NULs survive str fine.
    return [entry for entry in output.split("\x00") if entry != ""]


def parse_status_v2(output: str) -> dict[str, Any]:
    """Parse ``git status --porcelain=v2 --branch -z`` output.

    Returns ``{"branch": {...}, "entries": [...]}`` where each entry has
    ``path``, ``old_path`` (renames/copies), ``x``/``y`` status codes,
    staged/unstaged change kinds and conflict flags.  Branch headers carry
    ``oid`` (``None`` when unborn), ``head`` (``None`` when detached),
    ``upstream`` and ``ahead``/``behind`` counts.
    """
    branch: dict[str, Any] = {
        "oid": None,
        "head": None,
        "upstream": None,
        "ahead": 0,
        "behind": 0,
    }
    entries: list[dict[str, Any]] = []
    records = _split_nul(output)
    index = 0
    while index < len(records):
        record = records[index]
        index += 1
        if not record:
            continue
        if record.startswith("# branch.oid "):
            value = record[len("# branch.oid ") :].strip()
            branch["oid"] = None if value in {"(initial)", ""} else value
        elif record.startswith("# branch.head "):
            value = record[len("# branch.head ") :].strip()
            branch["head"] = None if value in {"(detached)", ""} else value
        elif record.startswith("# branch.upstream "):
            value = record[len("# branch.upstream ") :].strip()
            branch["upstream"] = value or None
        elif record.startswith("# branch.ab "):
            ahead = behind = 0
            for token in record[len("# branch.ab ") :].split():
                if token.startswith("+"):
                    with contextlib.suppress(ValueError):
                        ahead = int(token[1:])
                elif token.startswith("-"):
                    with contextlib.suppress(ValueError):
                        behind = int(token[1:])
            branch["ahead"] = ahead
            branch["behind"] = behind
        elif record.startswith("1 "):
            # 1 <xy> <subm> <mH> <mI> <mW> <hH> <hI> <path>
            parts = record.split(" ", 8)
            if len(parts) < 9:
                continue
            _, xy, _subm, _mh, _mi, _mw, _hh, _hi, path = parts
            x = xy[0] if len(xy) > 0 else "."
            y = xy[1] if len(xy) > 1 else "."
            entries.append(
                {
                    "path": path,
                    "old_path": None,
                    "x": x,
                    "y": y,
                    "kind": "ordinary",
                }
            )
        elif record.startswith("2 "):
            # 2 <xy> <subm> <mH> <mI> <mW> <hH> <hI> <X><score> <path>
            # followed by NUL + <origPath>.  Paths may contain spaces,
            # so split only the fixed leading fields.
            fields = record[2:].split(" ", 8)
            if len(fields) < 9:
                continue
            xy, _subm, _mh, _mi, _mw, _hh, _hi, score, path = fields
            old_path = records[index] if index < len(records) else path
            index += 1
            x = xy[0] if len(xy) > 0 else "."
            y = xy[1] if len(xy) > 1 else "."
            entries.append(
                {
                    "path": path,
                    "old_path": old_path,
                    "x": x,
                    "y": y,
                    "kind": "renamed"
                    if x in {"R", "C"} or y in {"R", "C"}
                    else "ordinary",
                }
            )
        elif record.startswith("u "):
            # u <xy> <subm> <m1> <m2> <m3> <mW> <h1> <h2> <h3> <path>
            parts = record.split(" ", 10)
            if len(parts) < 11:
                continue
            _, xy = parts[0], parts[1]
            path = parts[-1]
            x = xy[0] if len(xy) > 0 else "U"
            y = xy[1] if len(xy) > 1 else "U"
            entries.append(
                {"path": path, "old_path": None, "x": x, "y": y, "kind": "unmerged"}
            )
        elif record.startswith("? "):
            entries.append(
                {
                    "path": record[2:],
                    "old_path": None,
                    "x": "?",
                    "y": "?",
                    "kind": "untracked",
                }
            )
        elif record.startswith("! "):
            # Ignored paths are intentionally dropped.
            continue
    return {"branch": branch, "entries": entries}


def _change_from_v2_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """Map one parsed v2 entry to staged/unstaged file state dicts."""
    path: str = entry["path"]
    old_path: str | None = entry.get("old_path")
    x: str = entry.get("x", ".")
    y: str = entry.get("y", ".")
    kind: str = entry.get("kind", "ordinary")
    xy = f"{x}{y}"

    if kind == "untracked":
        return {
            "path": path,
            "old_path": None,
            "status": "A",
            "staged": None,
            "unstaged": "untracked",
            "conflict": None,
        }
    if kind == "unmerged" or xy in _CONFLICT_XY or (x == "U" or y == "U"):
        return {
            "path": path,
            "old_path": None,
            "status": "U",
            "staged": "U",
            "unstaged": "U",
            "conflict": xy if len(xy) == 2 else "UU",
        }
    staged: str | None = None
    unstaged: str | None = None
    # Staged side (index vs HEAD).
    if x not in {".", "?", "!"}:
        if x == "A":
            staged = "A"
        elif x == "D":
            staged = "D"
        elif x in {"R", "C"}:
            staged = "R" if x == "R" else "C"
        elif x == "M":
            staged = "M"
        elif x == "T":
            staged = "M"
        else:
            staged = "M"
    # Unstaged side (worktree vs index).
    if y not in {".", "?", "!"}:
        if y == "D":
            unstaged = "D"
        elif y in {"R", "C"}:
            unstaged = "R" if y == "R" else "C"
        elif y == "M":
            unstaged = "M"
        elif y == "T":
            unstaged = "M"
        else:
            unstaged = "M"
    if staged is None and unstaged is None:
        return {
            "path": path,
            "old_path": old_path,
            "status": "M",
            "staged": None,
            "unstaged": None,
            "conflict": None,
        }
    status = staged or unstaged or "M"
    return {
        "path": path,
        "old_path": old_path if (staged in {"R", "C"}) else None,
        "status": status,
        "staged": staged,
        "unstaged": unstaged,
        "conflict": None,
    }


def changes_from_status_v2(output: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return ``(changes, branch)`` from porcelain v2 ``-z`` output.

    ``changes`` holds one dict per path with ``path``, ``old_path``,
    ``status`` (``M``/``A``/``D``/``R``/``U``), ``staged`` (change kind or
    ``None``), ``unstaged`` (change kind/``untracked`` or ``None``) and
    ``conflict`` (``UU``/``AA``/… or ``None``).
    """
    parsed = parse_status_v2(output)
    changes: list[dict[str, Any]] = []
    for entry in parsed["entries"]:
        mapped = _change_from_v2_entry(entry)
        if mapped["staged"] is not None or mapped["unstaged"] is not None:
            changes.append(mapped)
    changes.sort(key=lambda item: item["path"])
    return changes, parsed["branch"]


# --- log / refs parsing -------------------------------------------------------


def parse_log_us_rs(output: str) -> list[dict[str, Any]]:
    """Parse ``git log --format=...%x1f...%x1e`` record output."""
    commits: list[dict[str, Any]] = []
    for record in output.split(RECORD_SEP):
        record = record.strip("\n")
        if not record.strip():
            continue
        fields = record.split(FIELD_SEP)
        if len(fields) < 11:
            continue
        (
            full,
            short,
            parents,
            author,
            author_email,
            author_date,
            committer,
            committer_email,
            committer_date,
            subject,
            body,
        ) = fields[:11]
        full = full.strip()
        if not full:
            continue
        commits.append(
            {
                "hash": full,
                "short_hash": short.strip() or full[:7],
                "message": subject.strip(),
                "body": body.strip("\n"),
                "author": author.strip(),
                "author_email": author_email.strip(),
                "author_date": author_date.strip(),
                "committer": committer.strip(),
                "committer_email": committer_email.strip(),
                "committer_date": committer_date.strip(),
                "parents": [p for p in parents.split() if p],
            }
        )
    return commits


def parse_stash_list(output: str) -> list[dict[str, Any]]:
    """Parse ``git stash list`` records formatted with the field separators.

    Each entry carries its selector (``stash@{n}``), the WIP commit hash and
    the base commit hash (first stash parent); the internal ``index on …`` /
    ``untracked files on …`` parents never become rows.
    """
    stashes: list[dict[str, Any]] = []
    for record in output.split(RECORD_SEP):
        record = record.strip("\n")
        if not record.strip():
            continue
        fields = record.split(FIELD_SEP)
        if len(fields) < 10:
            continue
        selector_raw, full, parents = (
            fields[0].strip(),
            fields[1].strip(),
            fields[2],
        )
        try:
            selector = validate_stash_selector(selector_raw)
        except ValueError:
            continue
        if not full:
            continue
        parent_hashes = [p for p in parents.split() if p]
        author, author_email, author_date = (
            fields[3].strip(),
            fields[4].strip(),
            fields[5].strip(),
        )
        committer, committer_email, committer_date = (
            fields[6].strip(),
            fields[7].strip(),
            fields[8].strip(),
        )
        message = fields[9].strip()
        stashes.append(
            {
                "selector": selector,
                "hash": full,
                "base_hash": parent_hashes[0] if parent_hashes else None,
                "message": message,
                "author": author,
                "author_email": author_email,
                "timestamp": author_date,
                "author_date": author_date,
                "committer": committer,
                "committer_email": committer_email,
                "committer_date": committer_date,
            }
        )
    return stashes


def parse_for_each_ref(
    output: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse ``git for-each-ref`` US-separated output into branches/remotes."""
    branches: list[dict[str, Any]] = []
    remotes: list[dict[str, Any]] = []
    for record in output.split(RECORD_SEP):
        record = record.strip("\n")
        if not record.strip():
            continue
        fields = record.split(FIELD_SEP)
        if len(fields) < 7:
            continue
        refname, short, obj, objtype, upstream, track, head = fields[:7]
        refname = refname.strip()
        short = short.strip()
        obj = obj.strip()
        if not refname or not obj:
            continue
        if refname.startswith("refs/heads/"):
            branches.append(
                {
                    "name": short,
                    "tip_hash": obj,
                    "upstream": upstream.strip() or None,
                    "track": track.strip() or "",
                    "current": head.strip() == "*",
                }
            )
        elif refname.startswith("refs/remotes/"):
            remotes.append({"name": short, "tip_hash": obj})
    return branches, remotes


def parse_ahead_behind(track: str) -> tuple[int, int]:
    """Parse ``[ahead N][, behind M]`` for-each-ref track strings."""
    ahead = behind = 0
    if not track:
        return 0, 0
    ahead_match = re.search(r"ahead (\d+)", track)
    behind_match = re.search(r"behind (\d+)", track)
    if ahead_match:
        ahead = int(ahead_match.group(1))
    if behind_match:
        behind = int(behind_match.group(1))
    return ahead, behind


def split_nul_fields(output: str) -> list[str]:
    """Split ``-z`` output preserving empty fields as separators."""
    if not output:
        return []
    fields = output.split("\x00")
    # Drop the single trailing empty field git appends.
    if fields and fields[-1] == "":
        fields.pop()
    return fields


def discovery_repo_roots(
    find_output: str, *, limit: int = GIT_DISCOVERY_MAX_REPOS
) -> list[str]:
    """Map ``find -print0`` output to repo root paths (pure helper)."""
    roots: list[str] = []
    for field in split_nul_fields(find_output):
        candidate = field.strip()
        if not candidate:
            continue
        # find prints the ".git" dir itself; parent is the worktree root.
        if candidate.endswith("/.git"):
            root = candidate[: -len("/.git")] or "/"
        elif candidate == ".git":
            root = "."
        else:
            continue
        if root != "/workspace" and not root.startswith("/workspace/"):
            continue
        if "/.git/" in candidate:
            continue
        if root not in roots:
            roots.append(root)
        if len(roots) >= limit:
            break
    roots.sort()
    return roots
