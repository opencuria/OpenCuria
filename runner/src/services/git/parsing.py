"""Parsers for porcelain status, log, ref and discovery output."""

from __future__ import annotations

import contextlib
import re
from collections.abc import Iterator

from typing_extensions import TypedDict

from src.runtime.json_values import JsonObject

from .protocol import FIELD_SEP, GIT_DISCOVERY_MAX_REPOS, RECORD_SEP
from .validation import validate_stash_selector

#: Exact ``--``-safe single-path working-tree file state.
_CONFLICT_XY = frozenset({"DD", "AU", "UD", "UA", "DU", "AA", "UU"})


class StatusBranch(TypedDict):
    """The ``# branch.*`` headers of porcelain v2 status."""

    oid: str | None
    head: str | None
    upstream: str | None
    ahead: int
    behind: int


class StatusEntry(TypedDict):
    """One changed path of porcelain v2 status with its XY codes."""

    path: str
    old_path: str | None
    x: str
    y: str
    kind: str


class ParsedStatus(TypedDict):
    """Branch headers and path entries of one porcelain v2 status."""

    branch: StatusBranch
    entries: list[StatusEntry]


class FileChange(TypedDict):
    """Staged/unstaged state of one changed path."""

    path: str
    old_path: str | None
    status: str
    staged: str | None
    unstaged: str | None
    conflict: str | None


class RefBranch(TypedDict):
    """A local branch from ``for-each-ref`` with its upstream tracking."""

    name: str
    tip_hash: str
    upstream: str | None
    track: str
    current: bool


class RefRemote(TypedDict):
    """A remote-tracking branch from ``for-each-ref``."""

    name: str
    tip_hash: str


# --- porcelain v2 -z status parsing -------------------------------------------


def _split_nul(output: str) -> list[str]:
    """Split ``-z`` git output on NUL, tolerating str transport."""
    if not output:
        return []
    # Runtime exec returns str; embedded NULs survive str fine.
    return [entry for entry in output.split("\x00") if entry != ""]


def _header_value(record: str, header: str, marker: str) -> str | None:
    """Return a ``# branch.<header>`` value, ``None`` when empty or *marker*."""
    value = record[len(header) :].strip()
    return None if value in {marker, ""} else value


def _apply_branch_header(branch: StatusBranch, record: str) -> None:
    """Record one ``# branch.*`` header (unknown headers are ignored)."""
    if record.startswith("# branch.oid "):
        oid = _header_value(record, "# branch.oid ", "(initial)")
        branch["oid"] = oid
    elif record.startswith("# branch.head "):
        branch["head"] = _header_value(record, "# branch.head ", "(detached)")
    elif record.startswith("# branch.upstream "):
        branch["upstream"] = record[len("# branch.upstream ") :].strip() or None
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


def _status_entry(
    path: str, old_path: str | None, xy: str, kind: str, *, default: str = "."
) -> StatusEntry:
    """Build one status entry from its XY code (missing codes get *default*)."""
    x = xy[0] if len(xy) > 0 else default
    y = xy[1] if len(xy) > 1 else default
    return {"path": path, "old_path": old_path, "x": x, "y": y, "kind": kind}


def _single_path_entry(record: str) -> StatusEntry | None:
    """Parse an ordinary, unmerged or untracked record (``None``: skip it)."""
    if record.startswith("1 "):
        # 1 <xy> <subm> <mH> <mI> <mW> <hH> <hI> <path>
        parts = record.split(" ", 8)
        if len(parts) < 9:
            return None
        return _status_entry(parts[8], None, parts[1], "ordinary")
    if record.startswith("u "):
        # u <xy> <subm> <m1> <m2> <m3> <mW> <h1> <h2> <h3> <path>
        parts = record.split(" ", 10)
        if len(parts) < 11:
            return None
        return _status_entry(parts[-1], None, parts[1], "unmerged", default="U")
    if record.startswith("? "):
        return _status_entry(record[2:], None, "??", "untracked")
    # Ignored paths ("! ") and unknown records are dropped.
    return None


def parse_status_v2(output: str) -> ParsedStatus:
    """Parse ``git status --porcelain=v2 --branch -z`` output.

    Returns ``{"branch": {...}, "entries": [...]}`` where each entry has
    ``path``, ``old_path`` (renames/copies), ``x``/``y`` status codes,
    staged/unstaged change kinds and conflict flags.  Branch headers carry
    ``oid`` (``None`` when unborn), ``head`` (``None`` when detached),
    ``upstream`` and ``ahead``/``behind`` counts.
    """
    branch: StatusBranch = {
        "oid": None,
        "head": None,
        "upstream": None,
        "ahead": 0,
        "behind": 0,
    }
    entries: list[StatusEntry] = []
    records = iter(_split_nul(output))
    for record in records:
        if record.startswith("# branch."):
            _apply_branch_header(branch, record)
        elif record.startswith("2 "):
            # 2 <xy> <subm> <mH> <mI> <mW> <hH> <hI> <X><score> <path>
            # followed by NUL + <origPath>.  Paths may contain spaces,
            # so split only the fixed leading fields.
            fields = record[2:].split(" ", 8)
            if len(fields) < 9:
                continue
            xy, path = fields[0], fields[8]
            entry = _status_entry(path, next(records, path), xy, "ordinary")
            if {entry["x"], entry["y"]} & {"R", "C"}:
                entry["kind"] = "renamed"
            entries.append(entry)
        else:
            entry = _single_path_entry(record)
            if entry is not None:
                entries.append(entry)
    return {"branch": branch, "entries": entries}


#: Change kinds per side; codes not listed count as a modification ("M").
_STAGED_KINDS = {"A": "A", "D": "D", "R": "R", "C": "C"}
_UNSTAGED_KINDS = {"D": "D", "R": "R", "C": "C"}
_UNCHANGED_CODES = frozenset({".", "?", "!"})


def _side_kind(code: str, kinds: dict[str, str]) -> str | None:
    """Return one side's change kind, ``None`` when that side is unchanged."""
    if code in _UNCHANGED_CODES:
        return None
    return kinds.get(code, "M")


def _change_from_v2_entry(entry: StatusEntry) -> FileChange:
    """Map one parsed v2 entry to staged/unstaged file state dicts."""
    path = entry["path"]
    x, y, kind = entry["x"], entry["y"], entry["kind"]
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
    if kind == "unmerged" or xy in _CONFLICT_XY or "U" in (x, y):
        conflict = xy if len(xy) == 2 else "UU"
        return {
            "path": path,
            "old_path": None,
            "status": "U",
            "staged": "U",
            "unstaged": "U",
            "conflict": conflict,
        }
    staged = _side_kind(x, _STAGED_KINDS)
    unstaged = _side_kind(y, _UNSTAGED_KINDS)
    renamed_in_index = staged in {"R", "C"} or (staged is None and unstaged is None)
    return {
        "path": path,
        "old_path": entry["old_path"] if renamed_in_index else None,
        "status": staged or unstaged or "M",
        "staged": staged,
        "unstaged": unstaged,
        "conflict": None,
    }


def changes_from_status_v2(output: str) -> tuple[list[FileChange], StatusBranch]:
    """Return ``(changes, branch)`` from porcelain v2 ``-z`` output.

    ``changes`` holds one dict per path with ``path``, ``old_path``,
    ``status`` (``M``/``A``/``D``/``R``/``U``), ``staged`` (change kind or
    ``None``), ``unstaged`` (change kind/``untracked`` or ``None``) and
    ``conflict`` (``UU``/``AA``/… or ``None``).
    """
    parsed = parse_status_v2(output)
    changes: list[FileChange] = []
    for entry in parsed["entries"]:
        mapped = _change_from_v2_entry(entry)
        if mapped["staged"] is not None or mapped["unstaged"] is not None:
            changes.append(mapped)
    changes.sort(key=lambda item: item["path"])
    return changes, parsed["branch"]


# --- log / refs parsing -------------------------------------------------------


def _us_records(output: str, min_fields: int) -> Iterator[list[str]]:
    """Yield the fields of each non-blank RS record with at least *min_fields*."""
    for raw in output.split(RECORD_SEP):
        record = raw.strip("\n")
        if not record.strip():
            continue
        fields = record.split(FIELD_SEP)
        if len(fields) >= min_fields:
            yield fields


def parse_log_us_rs(output: str) -> list[JsonObject]:
    """Parse ``git log --format=...%x1f...%x1e`` record output."""
    commits: list[JsonObject] = []
    for fields in _us_records(output, 11):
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


def _stash_entry(fields: list[str]) -> JsonObject | None:
    """Build one stash entry; ``None`` for an invalid selector or hash."""
    try:
        selector = validate_stash_selector(fields[0].strip())
    except ValueError:
        return None
    full = fields[1].strip()
    if not full:
        return None
    parent_hashes = [p for p in fields[2].split() if p]
    base_hash = parent_hashes[0] if parent_hashes else None
    author_date = fields[5].strip()
    return {
        "selector": selector,
        "hash": full,
        "base_hash": base_hash,
        "message": fields[9].strip(),
        "author": fields[3].strip(),
        "author_email": fields[4].strip(),
        "timestamp": author_date,
        "author_date": author_date,
        "committer": fields[6].strip(),
        "committer_email": fields[7].strip(),
        "committer_date": fields[8].strip(),
    }


def parse_stash_list(output: str) -> list[JsonObject]:
    """Parse ``git stash list`` records formatted with the field separators.

    Each entry carries its selector (``stash@{n}``), the WIP commit hash and
    the base commit hash (first stash parent); the internal ``index on …`` /
    ``untracked files on …`` parents never become rows.
    """
    stashes: list[JsonObject] = []
    for fields in _us_records(output, 10):
        entry = _stash_entry(fields)
        if entry is not None:
            stashes.append(entry)
    return stashes


def parse_for_each_ref(output: str) -> tuple[list[RefBranch], list[RefRemote]]:
    """Parse ``git for-each-ref`` US-separated output into branches/remotes."""
    branches: list[RefBranch] = []
    remotes: list[RefRemote] = []
    for fields in _us_records(output, 7):
        refname, short, tip_hash, _objtype, upstream, track, head = fields[:7]
        refname = refname.strip()
        short = short.strip()
        tip_hash = tip_hash.strip()
        if not refname or not tip_hash:
            continue
        if refname.startswith("refs/heads/"):
            branches.append(
                {
                    "name": short,
                    "tip_hash": tip_hash,
                    "upstream": upstream.strip() or None,
                    "track": track.strip() or "",
                    "current": head.strip() == "*",
                }
            )
        elif refname.startswith("refs/remotes/"):
            remotes.append({"name": short, "tip_hash": tip_hash})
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
