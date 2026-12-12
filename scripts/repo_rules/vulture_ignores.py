"""vulture ignore patterns that still hide something.

Each Python project's ``[tool.vulture]`` ``ignore_names`` and
``ignore_decorators`` are global patterns: a pattern hides every dead
definition it matches, anywhere in the project. vulture runs with both lists
emptied, once with the project's own excludes (as ``vulture`` runs in CI) and,
where the project excludes declarative modules, once with only the generated
and migration excludes (as the backend's ``tests/project/test_dead_code.py``
scans). A name pattern must match the name of a finding, a decorator pattern a
decorator of a finding's definition, in one of the runs; otherwise it hides
nothing and is stale.
"""

from __future__ import annotations

import ast
import fnmatch
import re
import shutil
import sysconfig
import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from repo_rules.repository import REPO_ROOT, run_program

PROJECTS = ("backend", "runner", "push-proxy", "packages/computer-use")
#: Excludes that only drop generated code and migrations (no source to judge).
_GENERATED = re.compile(r"(?:^|/)(?:generated|migrations)(?:/|$)")
_FINDING = re.compile(
    r"^(?P<path>[^:\n]+):(?P<line>\d+): unused [\w ]+ '(?P<name>[^']+)'", re.MULTILINE
)
_NOTHING = "__vulture_ignores_nothing__"


@dataclass(frozen=True)
class Finding:
    """What vulture reported: a project-relative path, a line and a name."""

    path: str
    line: int
    name: str


@dataclass(frozen=True)
class Ignores:
    """The vulture configuration of one project."""

    names: tuple[str, ...]
    decorators: tuple[str, ...]
    exclude: tuple[str, ...]


def ignores(pyproject: str) -> Ignores:
    """Return the ``[tool.vulture]`` ignore lists and excludes of a pyproject text."""
    table = tomllib.loads(pyproject).get("tool", {}).get("vulture", {})
    return Ignores(
        tuple(table.get("ignore_names", [])),
        tuple(table.get("ignore_decorators", [])),
        tuple(table.get("exclude", [])),
    )


def scopes(config: Ignores) -> list[tuple[str, ...]]:
    """Return the exclude lists to scan with: the project's, then generated only."""
    generated = tuple(e for e in config.exclude if _GENERATED.search(e))
    return [config.exclude, generated] if generated != config.exclude else [generated]


def vulture_findings(project: Path, exclude: Sequence[str]) -> list[Finding]:
    """Run vulture in *project* with no ignores and the given excludes."""
    vulture = shutil.which("vulture", path=sysconfig.get_path("scripts")) or (
        shutil.which("vulture")
    )
    if vulture is None:
        message = "the vulture ignore check needs vulture (requirements-dev.txt)"
        raise RuntimeError(message)
    argv = [vulture, f"--ignore-names={_NOTHING}", f"--ignore-decorators=@{_NOTHING}"]
    argv.append(f"--exclude={','.join(exclude) or _NOTHING}")
    run = run_program(argv, project)
    if run.returncode not in {0, 3}:
        raise RuntimeError(run.stderr.decode("utf-8", "replace"))
    return [
        Finding(m.group("path"), int(m.group("line")), m.group("name"))
        for m in _FINDING.finditer(run.stdout.decode("utf-8"))
    ]


def _decorator_name(node: ast.expr) -> str:
    """Return vulture's name of a decorator: ``@app.get`` for ``@app.get("/")``."""
    if isinstance(node, ast.Call):
        node = node.func
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return "@" + ".".join(reversed(parts))


def decorators(source: str, line: int) -> set[str]:
    """Return the decorators of the definition vulture reports at *line*."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            lines = {node.lineno, *(d.lineno for d in node.decorator_list)}
            if line in lines:
                found.update(_decorator_name(d) for d in node.decorator_list)
    return found


def stale(config: Ignores, findings: Iterable[Finding], project: Path) -> list[str]:
    """Return the ignore patterns of *config* that match none of *findings*."""
    seen = list(findings)
    names = {finding.name for finding in seen}
    sources: dict[str, str] = {}
    used_decorators: set[str] = set()
    for finding in seen:
        if finding.path not in sources:
            sources[finding.path] = (project / finding.path).read_text(encoding="utf-8")
        used_decorators |= decorators(sources[finding.path], finding.line)
    return [
        *(
            f"ignore_names {pattern!r} hides nothing; drop it"
            for pattern in config.names
            if not any(fnmatch.fnmatchcase(name, pattern) for name in names)
        ),
        *(
            f"ignore_decorators {pattern!r} hides nothing; drop it"
            for pattern in config.decorators
            if not any(fnmatch.fnmatchcase(d, pattern) for d in used_decorators)
        ),
    ]


def project_problems(project: str, root: Path = REPO_ROOT) -> list[str]:
    """Return the stale vulture ignore patterns of *project*."""
    directory = root / project
    config = ignores((directory / "pyproject.toml").read_text(encoding="utf-8"))
    findings = [
        f for exclude in scopes(config) for f in vulture_findings(directory, exclude)
    ]
    return [
        f"{project}/pyproject.toml: {problem}"
        for problem in stale(config, findings, directory)
    ]
