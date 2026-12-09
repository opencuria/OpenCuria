"""Ruff per-file ignores that still suppress something, and API owners that own one API.

Every ``[lint.per-file-ignores]`` entry of the shared ``ruff.toml`` must name
tracked Python files and, for each of its rules, suppress at least one finding
in them: Ruff runs once over the projects with all per-file ignores removed.
An entry that ignores only TID251 (banned APIs) is an owner: the comment above
it names the API it owns (``# httpx.Client/AsyncClient: <reason>``; a group of
owners shares the comment above the first), and its findings may only concern
that API, so an owner can neither go stale nor quietly start using another
banned API.
"""

from __future__ import annotations

import json
import re
import shutil
import sysconfig
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from repo_rules.repository import REPO_ROOT, matches, run_program

RUFF_CONFIG = "ruff.toml"
#: The folders Ruff lints with configurations that extend ``ruff.toml``.
RUFF_ROOTS = ("backend", "runner", "push-proxy", "scripts")
OWNED_RULE = "TID251"

_ENTRY = re.compile(r'^"(?P<pattern>[^"]+)"\s*=')
_OWNER_COMMENT = re.compile(r"^#\s*(?P<apis>[A-Za-z_][\w.]*(?:/[A-Za-z_][\w.]*)*):\s")
_BANNED = re.compile(r"^`(?P<api>[^`]+)` is banned")
_CODE = re.compile(r'"([A-Z]+[0-9]*)"')


@dataclass(frozen=True)
class PerFileIgnore:
    """One per-file-ignores entry and, for an owner, the APIs it owns."""

    pattern: str
    codes: tuple[str, ...]
    owns: frozenset[str] | None


@dataclass(frozen=True)
class Finding:
    """A Ruff finding: repository-relative path, rule code and message."""

    path: str
    code: str
    message: str


def _owned_apis(comment: str) -> frozenset[str] | None:
    """Return ``{"httpx.Client", "httpx.AsyncClient"}`` for ``# httpx.Client/AsyncClient: ...``."""
    match = _OWNER_COMMENT.match(comment)
    if match is None:
        return None
    apis: list[str] = []
    for name in match.group("apis").split("/"):
        module = apis[-1].rpartition(".")[0] if apis else ""
        apis.append(name if "." in name or not module else f"{module}.{name}")
    return frozenset(apis)


def per_file_ignores(text: str) -> list[PerFileIgnore]:
    """Return the ``[lint.per-file-ignores]`` entries of a ``ruff.toml`` text.

    Entries are ``"<glob>" = ["CODE", ...]``, the list on one or more lines.
    """
    ignores: list[PerFileIgnore] = []
    section = False
    comment: frozenset[str] | None = None
    entry: tuple[str, list[str]] | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if entry is not None:
            entry[1].extend(_CODE.findall(line.partition("#")[0]))
        elif line.startswith("["):
            section = line == "[lint.per-file-ignores]"
        elif section and line.startswith("#"):
            comment = _owned_apis(line) or comment
        elif section and (match := _ENTRY.match(line)):
            entry = (match.group("pattern"), [])
            entry[1].extend(_CODE.findall(line[match.end() :].partition("#")[0]))
        elif section and not line:
            comment = None
        if entry is not None and "]" in line.partition("#")[0]:
            pattern, codes = entry
            owns = comment if codes == [OWNED_RULE] else None
            ignores.append(PerFileIgnore(pattern, tuple(codes), owns))
            entry = None
    return ignores


def _selects(rule: str, code: str) -> bool:
    """Whether the ignored *rule* (``D``, ``ANN``, ``S105``) covers finding *code*."""
    return re.fullmatch(re.escape(rule) + r"\d*", code) is not None


def ignore_problems(
    ignores: Iterable[PerFileIgnore], findings: Sequence[Finding], files: Sequence[str]
) -> list[str]:
    """Return the entries that name no file, suppress nothing or use a foreign API."""
    problems: list[str] = []
    for ignore in ignores:
        prefix = f"{RUFF_CONFIG}: {ignore.pattern!r}"
        if not any(matches(path, ignore.pattern) for path in files):
            problems.append(f"{prefix} names no tracked Python file")
            continue
        own = [f for f in findings if matches(f.path, ignore.pattern)]
        problems.extend(
            f"{prefix} ignores {code}, which reports nothing there; drop it"
            for code in ignore.codes
            if not any(_selects(code, finding.code) for finding in own)
        )
        if list(ignore.codes) == [OWNED_RULE]:
            problems.extend(_owner_problems(prefix, ignore, own))
    return problems


def _owner_problems(
    prefix: str, ignore: PerFileIgnore, findings: Sequence[Finding]
) -> list[str]:
    if ignore.owns is None:
        return [f"{prefix} owns a banned API but no comment above names it"]
    used: set[str] = set()
    for finding in findings:
        banned = _BANNED.match(finding.message)
        if finding.code == OWNED_RULE and banned is not None:
            used.add(banned.group("api"))
    return [
        f"{prefix} uses banned {api}; its comment owns only {sorted(ignore.owns)}"
        for api in sorted(used - ignore.owns)
    ]


def ruff_findings(
    codes: Iterable[str], root: Path = REPO_ROOT, folders: Sequence[str] = RUFF_ROOTS
) -> list[Finding]:
    """Run Ruff over *folders* for *codes*, with every per-file ignore removed."""
    ruff = shutil.which("ruff", path=sysconfig.get_path("scripts")) or shutil.which(
        "ruff"
    )
    if ruff is None:
        message = "the per-file ignore check needs Ruff (requirements-dev.txt)"
        raise RuntimeError(message)
    argv = [
        ruff,
        "check",
        "--no-cache",
        "--force-exclude",
        "--exit-zero",
        "--output-format=json",
        f"--select={','.join(sorted(set(codes)))}",
        "--config=lint.per-file-ignores = {}",
        *folders,
    ]
    run = run_program(argv, root)
    if run.returncode != 0:
        raise RuntimeError(run.stderr.decode("utf-8", "replace"))
    return [
        Finding(
            Path(item["filename"]).resolve().relative_to(root).as_posix(),
            item["code"],
            item["message"],
        )
        for item in json.loads(run.stdout)
    ]
