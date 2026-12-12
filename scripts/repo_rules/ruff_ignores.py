"""Ruff per-file ignores that still suppress something, and API owners that own one API.

Every ``[lint.per-file-ignores]`` entry of the shared ``ruff.toml`` must name
tracked Python files and, for each of its rules, suppress at least one finding
in them: Ruff runs once over the projects with all per-file ignores removed.
An entry that ignores only TID251 (banned APIs) is an owner: the comment above
it names the API it owns (``# httpx.Client/AsyncClient: <reason>``; a group of
owners shares the comment above the first), and its findings may only concern
that API, so an owner can neither go stale nor quietly start using another
banned API. An entry that ignores TID251 among other rules (the tests) names
its APIs in the comment on the TID251 line, with the same consequence. Only rules the shared selection enables count: an ignore of a rule
no project selects suppresses nothing.

Each project's own Ruff configuration (``pyproject.toml`` ``[tool.ruff]`` or a
``ruff.toml`` below the root) extends the shared file and may set only its
target version, its first-party packages and excludes of migrations, so every
rule, budget and ignore lives in ``ruff.toml``.
"""

from __future__ import annotations

import json
import re
import shutil
import sysconfig
import tomllib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, cast

from repo_rules.repository import REPO_ROOT, matches, run_program

RUFF_CONFIG = "ruff.toml"
#: The folders Ruff lints with configurations that extend ``ruff.toml``.
RUFF_ROOTS = ("backend", "runner", "push-proxy", "scripts", "packages/computer-use")
OWNED_RULE = "TID251"
#: Ruff's selection where a configuration names none.
RUFF_DEFAULTS = ("E4", "E7", "E9", "F")
#: The settings a project's Ruff configuration may hold (dotted TOML keys).
PROJECT_KEYS = frozenset(
    {"extend", "target-version", "extend-exclude", "lint.isort.known-first-party"}
)
#: What a project may exclude on top of the shared excludes: Django migrations.
_MIGRATIONS = re.compile(r"(?:\*\*?/)*\*?/?migrations/\*\*?")

_ENTRY = re.compile(r'^"(?P<pattern>[^"]+)"\s*=')
_API = r"[A-Za-z_][\w.]*(?:/[A-Za-z_][\w.]*)*"
_OWNER_COMMENT = re.compile(rf"^#\s*(?P<apis>{_API}(?:,\s*{_API})*):\s")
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
    """Return the APIs a comment names before its colon.

    ``# httpx.Client/AsyncClient, libvirt: ...`` names ``httpx.Client``,
    ``httpx.AsyncClient`` and ``libvirt`` (a name after ``/`` shares the module
    of the one before it).
    """
    match = _OWNER_COMMENT.match(comment)
    if match is None:
        return None
    apis: list[str] = []
    for group in match.group("apis").split(","):
        names: list[str] = []
        for name in group.strip().split("/"):
            module = names[-1].rpartition(".")[0] if names else ""
            names.append(name if "." in name or not module else f"{module}.{name}")
        apis.extend(names)
    return frozenset(apis)


def per_file_ignores(text: str) -> list[PerFileIgnore]:
    """Return the ``[lint.per-file-ignores]`` entries of a ``ruff.toml`` text.

    Entries are ``"<glob>" = ["CODE", ...]``, the list on one or more lines.
    """
    ignores: list[PerFileIgnore] = []
    section = False
    comment: frozenset[str] | None = None
    entry: tuple[str, list[str]] | None = None
    inline: frozenset[str] | None = None
    for raw in text.splitlines():
        line = raw.strip()
        code, _, note = line.partition("#")
        if entry is not None:
            entry[1].extend(_CODE.findall(code))
        elif line.startswith("["):
            section = line == "[lint.per-file-ignores]"
        elif section and line.startswith("#"):
            comment = _owned_apis(line) or comment
        elif section and (match := _ENTRY.match(line)):
            entry = (match.group("pattern"), [])
            entry[1].extend(_CODE.findall(line[match.end() :].partition("#")[0]))
        elif section and not line:
            comment = None
        if entry is not None and f'"{OWNED_RULE}"' in code and note:
            inline = _owned_apis(f"# {note.strip()}")
        if entry is not None and "]" in code:
            pattern, codes = entry
            owns = comment if codes == [OWNED_RULE] else inline
            ignores.append(PerFileIgnore(pattern, tuple(codes), owns))
            entry, inline = None, None
    return ignores


def _selects(rule: str, code: str) -> bool:
    """Whether the ignored *rule* (``D``, ``ANN``, ``S105``) covers finding *code*.

    ``PL`` is Pylint's prefix over its categories (``PLR0911``, ``PLW0603``).
    """
    category = "[CERW]" if rule == "PL" else ""
    return re.fullmatch(re.escape(rule) + category + r"\d*", code) is not None


def selection(config_text: str) -> Callable[[str], bool]:
    """Return whether the shared ``ruff.toml`` enables a finding's rule code.

    A code is enabled when a ``select``/``extend-select`` prefix covers it and
    no ``ignore`` prefix does (Ruff's prefix semantics: ``D`` covers ``D103``).
    """
    lint = tomllib.loads(config_text).get("lint", {})
    chosen = [*lint.get("select", RUFF_DEFAULTS), *lint.get("extend-select", [])]
    ignored = list(lint.get("ignore", []))

    def enabled(code: str) -> bool:
        return any(_selects(rule, code) for rule in chosen) and not any(
            _selects(rule, code) for rule in ignored
        )

    return enabled


def _leaves(table: Mapping[str, Any], prefix: str = "") -> Iterable[tuple[str, Any]]:
    """Yield the dotted keys of a TOML table with their values."""
    for key, value in table.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict):
            yield from _leaves(cast("dict[str, Any]", value), f"{name}.")
        else:
            yield name, value


def project_config_problems(path: str, ruff: Mapping[str, Any]) -> list[str]:
    """Return the settings of a project's Ruff configuration beyond PROJECT_KEYS.

    *ruff* is the parsed ``[tool.ruff]`` table of a ``pyproject.toml`` (or a
    whole project ``ruff.toml``) at repository path *path*; it must extend the
    shared ``ruff.toml``.
    """
    problems: list[str] = []
    folder = PurePosixPath(path).parent
    depth = len(folder.parts)
    expected = "/".join([".."] * depth + [RUFF_CONFIG])
    if ruff.get("extend") != expected:
        problems.append(f"{path}: Ruff must extend {expected!r}")
    for key, value in _leaves(ruff):
        if key not in PROJECT_KEYS:
            problems.append(
                f"{path}: Ruff setting {key!r} belongs in {RUFF_CONFIG} "
                f"(projects set only {sorted(PROJECT_KEYS)})"
            )
        elif key == "extend-exclude":
            problems.extend(
                f"{path}: extend-exclude {pattern!r} is not a migrations folder"
                for pattern in value
                if not _MIGRATIONS.fullmatch(str(pattern))
            )
    return problems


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
        if OWNED_RULE in ignore.codes:
            problems.extend(_owner_problems(prefix, ignore, own))
    return problems


def _owner_problems(
    prefix: str, ignore: PerFileIgnore, findings: Sequence[Finding]
) -> list[str]:
    if ignore.owns is None:
        return [f"{prefix} ignores {OWNED_RULE} but no comment names the APIs it owns"]
    used: set[str] = set()
    for finding in findings:
        banned = _BANNED.match(finding.message)
        if finding.code == OWNED_RULE and banned is not None:
            used.add(banned.group("api"))
    return [
        f"{prefix} uses banned {api}; its comment owns only {sorted(ignore.owns)}"
        for api in sorted(used - ignore.owns)
    ]


def project_problems(texts: Mapping[str, str | None]) -> list[str]:
    """Check every project Ruff configuration among the tracked *texts*.

    Project configurations are ``ruff.toml``/``.ruff.toml`` files below the root
    and the ``[tool.ruff]`` table of any ``pyproject.toml``.
    """
    problems: list[str] = []
    for path, text in sorted(texts.items()):
        name = PurePosixPath(path).name
        if text is None or path == RUFF_CONFIG:
            continue
        if name in {"ruff.toml", ".ruff.toml"}:
            problems.extend(project_config_problems(path, tomllib.loads(text)))
        elif name == "pyproject.toml":
            ruff = tomllib.loads(text).get("tool", {}).get("ruff")
            if ruff is not None:
                problems.extend(project_config_problems(path, ruff))
    return problems


def ruff_findings(
    codes: Iterable[str], root: Path = REPO_ROOT, folders: Sequence[str] = RUFF_ROOTS
) -> list[Finding]:
    """Run Ruff over *folders* for *codes*, with every per-file ignore removed.

    Only findings of rules the shared configuration enables are returned.
    """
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
    # --select turns the codes on even where the configuration does not.
    enabled = selection((root / RUFF_CONFIG).read_text(encoding="utf-8"))
    return [
        Finding(
            Path(item["filename"]).resolve().relative_to(root).as_posix(),
            item["code"],
            item["message"],
        )
        for item in json.loads(run.stdout)
        if enabled(item["code"])
    ]
