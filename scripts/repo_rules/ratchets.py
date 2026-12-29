"""Ratchets against the base revision: what a change may only tighten.

The committed gates hold their own limits (budgets, floors, strict lists,
contracts, selections, allowlists); a commit that loosens a limit together
with the code it lets through passes every one of them. This check compares
the gate files of the working tree with those of a base revision and reports
each loosening:

- a suppression budget count rises; a coverage or mutation floor drops, or a
  floor group disappears while its source still exists;
- a file leaves the Pyright strict list, or a Pyright setting gets weaker;
- an import-linter contract disappears, stops being exhaustive or gains
  ``ignore_imports``;
- a Ruff rule leaves the selection (or preview goes off), the shared ignores
  or per-file ignores grow (in any key Ruff reads them from), a budget
  (mccabe, pylint) rises, a banned API leaves the list, the docstring
  convention changes, the shared or a project configuration excludes more;
- a ``tsconfig.strictest.json`` option is removed or changed;
- a dependency-cruiser rule disappears or gets a weaker severity;
- a Stryker ``mutate`` entry or a mutmut ``only_mutate`` entry disappears, or
  a Stryker ``floor`` drops;
- a mutation-equivalents entry is added while its module is unchanged;
- an allowlist of the repository rules, vulture, coverage, deptry or pytest
  grows, or pytest loses an ``addopts`` option.

A gate file that is new (absent at the base) starts its ratchet. A deliberate
loosening needs a reviewed reason: a ``RATCHET-RELAX: <reason>`` line in the
pull request body (``RATCHET_RELAX``) or in a commit message of the range; the
check then prints the loosenings with the reasons and passes.

Usage, from ``scripts/``: ``python3 -m repo_rules.ratchets [--base <rev>]``.
The base is the merge base of ``HEAD`` and ``--base`` (default
``$RATCHET_BASE``, else ``origin/main``, else ``main``).
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shutil
import sys
import tomllib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, cast

from repo_rules.repository import REPO_ROOT, matches, run_program
from repo_rules.ruff_ignores import ignored_codes, ignored_per_file, selection

RELAX = re.compile(r"^\s*RATCHET-RELAX:\s*(?P<reason>\S.*)$", re.MULTILINE)
#: The projects mutmut runs in (their ``[tool.mutmut]``).
PYTHON_PROJECTS = ("backend", "runner", "push-proxy")
#: Where the floor groups of each coverage/mutation floors file live.
FLOOR_ROOTS: Mapping[str, str] = {
    "backend": "backend",
    "runner": "runner",
    "push-proxy": "push-proxy",
    "webapp": "webapp",
    "mobile": "mobile",
    "mobile-logic": "mobile",
    "mobile-ui": "mobile",
    "chat-core": "packages/chat-core",
    "client": "packages/client",
    "computer-use": "packages/computer-use",
}
EQUIVALENTS = {
    "backend": "backend",
    "runner": "runner",
    "push-proxy": "push-proxy",
    "webapp": "webapp",
    "mobile": "mobile",
    "packages/client": "packages/client",
}
#: What decides the mutants of a TypeScript project: its Stryker config, the
#: shared one and the patched Stryker core.
STRYKER_SETUP = {
    "webapp": "stryker.webapp.config.mjs",
    "mobile": "stryker.mobile.config.mjs",
    "packages/client": "stryker.client.config.mjs",
}
STRYKER_SHARED = re.compile(
    r"stryker\.shared\.mjs|patches/@stryker-mutator\+[^/]+\.patch"
)
#: Allowlists of the repository rules: module, constant (entries may only go).
ALLOWLISTS = (
    ("scripts/repo_rules/file_size.py", "EXCEPTIONS"),
    ("scripts/repo_rules/word_ban.py", "ALLOWLIST"),
    ("scripts/repo_rules/scope.py", "OUT_OF_SCOPE"),
    ("scripts/repo_rules/test_layout.py", "HELPERS"),
    ("scripts/repo_rules/test_layout.py", "ENTRY_POINTS"),
    ("scripts/repo_rules/test_layout_ts.py", "HELPERS"),
    ("scripts/repo_rules/test_layout_ts.py", "UNTESTED"),
    ("scripts/repo_rules/test_layout_ts.py", "ELSEWHERE"),
    ("scripts/repo_rules/coverage_floors_ts.py", "UNLOADED"),
    ("scripts/repo_rules/secret_safe_logs.py", "FULL_TEXT"),
    ("scripts/repo_rules/declaration_files.py", "DECLARATIONS"),
    ("scripts/repo_rules/test_skips.py", "RUNNER_SKIPS"),
)
#: pyproject.toml lists that may only shrink (allowlists) or only grow.
SHRINKING_LISTS = (
    "tool.vulture.ignore_names",
    "tool.vulture.ignore_decorators",
    "tool.vulture.exclude",
    "tool.coverage.run.omit",
    "tool.coverage.report.exclude_also",
    "tool.ruff.extend-exclude",
)
GROWING_LISTS = ("tool.pytest.ini_options.addopts", "tool.mutmut.only_mutate")
MUTMUT_LAUNCHER = "scripts/repo_rules/mutmut_launcher.py"
SEVERITY = {"none": 0, "information": 1, "warning": 2, "error": 3}
CHECKING_MODE = {"off": 0, "basic": 1, "standard": 2, "strict": 3}

Read = Callable[[str], "str | None"]


@dataclass(frozen=True)
class Tree:
    """The gate files of one side: a revision or the working tree."""

    read: Read
    files: frozenset[str] = field(default_factory=frozenset[str])


@dataclass(frozen=True)
class Change:
    """Both sides of the comparison and the files the range changed."""

    before: Tree
    after: Tree
    changed: frozenset[str]

    def json(self, path: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Return the JSON object of *path* on both sides (None where absent)."""
        return _json(self.before.read(path)), _json(self.after.read(path))

    def toml(self, path: str) -> tuple[dict[str, Any], dict[str, Any]]:
        """Return the parsed TOML of *path* on both sides ({} where absent)."""
        return _toml(self.before.read(path)), _toml(self.after.read(path))


def _dict(value: object) -> dict[str, Any]:
    return cast("dict[str, Any]", value) if isinstance(value, dict) else {}


def _list(value: object) -> list[Any]:
    return cast("list[Any]", value) if isinstance(value, list) else []


def _json(text: str | None) -> dict[str, Any] | None:
    return None if text is None else _dict(json.loads(text))


def _toml(text: str | None) -> dict[str, Any]:
    return {} if text is None else tomllib.loads(text)


def _get(table: Mapping[str, Any], dotted: str) -> object:
    value: object = table
    for key in dotted.split("."):
        value = _dict(value).get(key)
    return value


def _exists(files: Iterable[str], path: str) -> bool:
    """Whether *path* is a tracked file or a folder that holds one."""
    prefix = path.rstrip("/") + "/"
    return any(f == path or f.startswith(prefix) for f in files)


def budget_problems(change: Change, names: Iterable[str]) -> list[str]:
    """Suppression budgets may only shrink."""
    problems: list[str] = []
    for name in sorted(names):
        path = f"scripts/repo_rules/budgets/{name}"
        before, after = change.json(path)
        if before is None:
            continue
        counts = _dict(after)
        problems.extend(
            f"{path}: {kind} {before.get(kind, 0)} -> {counts.get(kind, 0)} "
            "(a budget may only shrink)"
            for kind in sorted(set(before) | set(counts))
            if counts.get(kind, 0) > before.get(kind, 0)
        )
    return problems


def _group_remains(files: Iterable[str], root: str, group: str) -> bool:
    """Whether a floor group still has something to measure.

    ``<folder>/*`` measures the modules directly in a folder. A package marker
    alone is none: coverage_floors asks for a floor as soon as it holds code.
    """
    name = group.partition(":")[0]
    folder = name.removesuffix("/*")
    if folder != name:
        modules = (PurePosixPath(f) for f in files)
        return any(
            f.parent == PurePosixPath(root, folder) and f.name != "__init__.py"
            for f in modules
        )
    return name in {"total", ".", "*"} or _exists(files, f"{root}/{name}")


def floor_problems(change: Change, kind: str, names: Iterable[str]) -> list[str]:
    """Coverage and mutation floors may only rise; a group goes with its source."""
    problems: list[str] = []
    for name in sorted(names):
        path = f"scripts/repo_rules/{kind}/{name}"
        before, after = change.json(path)
        if before is None:
            continue
        old, new = _dict(before.get("floors")), _dict(_dict(after).get("floors"))
        root = FLOOR_ROOTS.get(PurePosixPath(name).stem, PurePosixPath(name).stem)
        for group, floor in sorted(old.items()):
            if group in new:
                if new[group] < floor:
                    problems.append(f"{path}: {group} {floor} -> {new[group]}")
                continue
            if _group_remains(change.after.files, root, group):
                problems.append(f"{path}: the floor of {group} is gone")
    return problems


def _strict_files(
    entries: Iterable[str], project: str, files: Iterable[str]
) -> set[str]:
    covered: set[str] = set()
    for entry in entries:
        path = f"{project}/{entry.rstrip('/')}"
        glob = any(char in entry for char in "*?[")
        covered.update(
            f
            for f in files
            if f.endswith((".py", ".pyi"))
            and (matches(f, path) if glob else f == path or f.startswith(path + "/"))
        )
    return covered


def _pyright_weaker(key: str, old: object, new: object) -> bool:
    if key.startswith("report") and isinstance(old, str):
        return SEVERITY.get(str(new), 0) < SEVERITY.get(old, 0)
    if key == "typeCheckingMode":
        return CHECKING_MODE.get(str(new), 0) < CHECKING_MODE.get(str(old), 0)
    if key == "enableTypeIgnoreComments":
        return old is False and new is not False
    if key.startswith("strict") and isinstance(old, bool):
        return old and new is not True
    return False


def _pyright_settings(
    path: str, before: Mapping[str, Any], after: Mapping[str, Any]
) -> list[str]:
    return [
        f"{path}: Pyright {key} {old!r} -> {after.get(key)!r}"
        for key, old in sorted(before.items())
        if _pyright_weaker(key, old, after.get(key))
    ]


def pyright_problems(change: Change, projects: Iterable[str]) -> list[str]:
    """Files stay in the strict list and Pyright settings stay as strict."""
    problems: list[str] = []
    for project in projects:
        path = f"{project}/pyproject.toml"
        before, after = (_dict(_get(t, "tool.pyright")) for t in change.toml(path))
        if not before:
            continue
        files = sorted(change.after.files)
        lost = _strict_files(_list(before.get("strict")), project, files) - (
            _strict_files(_list(after.get("strict")), project, files)
        )
        problems.extend(
            f"{path}: {f} left the Pyright strict list" for f in sorted(lost)
        )
        problems.extend(_pyright_settings(path, before, after))
        old_envs = {
            str(_dict(e).get("root")): _dict(e)
            for e in _list(before.get("executionEnvironments"))
        }
        for env in map(_dict, _list(after.get("executionEnvironments"))):
            old_env = old_envs.get(str(env.get("root")))
            if old_env is not None:
                where = f"{path} [{env.get('root')}]"
                problems.extend(_pyright_settings(where, old_env, env))
    return problems


def _contracts(table: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    contracts = map(_dict, _list(_get(table, "tool.importlinter.contracts")))
    return {str(c.get("name")): c for c in contracts}


def import_contract_problems(change: Change, projects: Iterable[str]) -> list[str]:
    """Import contracts stay, stay exhaustive and gain no ignore_imports."""
    problems: list[str] = []
    for project in projects:
        path = f"{project}/pyproject.toml"
        before, after = (_contracts(t) for t in change.toml(path))
        for name, old in sorted(before.items()):
            new = after.get(name)
            if new is None:
                problems.append(f"{path}: import contract {name!r} is gone")
                continue
            if old.get("exhaustive") and not new.get("exhaustive"):
                problems.append(
                    f"{path}: import contract {name!r} is no longer exhaustive"
                )
        for name, new in sorted(after.items()):
            added = set(_list(new.get("ignore_imports"))) - set(
                _list(before.get(name, {}).get("ignore_imports"))
            )
            problems.extend(
                f"{path}: import contract {name!r} ignores {entry!r}"
                for entry in sorted(added)
            )
    return problems


#: Where the shared Ruff configuration excludes files (from every tool or from
#: the linter).
RUFF_EXCLUDES = ("exclude", "extend-exclude", "lint.exclude")


def ruff_problems(change: Change) -> list[str]:
    """Check that Ruff's selection, ignores, budgets and banned APIs stay as strict.

    Ignores count wherever Ruff reads them: ``ignore`` and ``extend-ignore``,
    ``per-file-ignores`` and ``extend-per-file-ignores``, under ``lint`` or as
    their top-level aliases (outside ``lint``).
    """
    old_text, new_text = change.before.read("ruff.toml"), change.after.read("ruff.toml")
    if old_text is None or new_text is None:
        return []
    before, after = tomllib.loads(old_text), tomllib.loads(new_text)
    enabled = selection(new_text)
    old_enabled = selection(old_text)
    chosen = ("lint.select", "lint.extend-select", "select", "extend-select")
    problems = [
        f"ruff.toml: {code} is no longer selected"
        for code in sorted({str(c) for k in chosen for c in _list(_get(before, k))})
        if old_enabled(code) and not enabled(code)
    ]
    if _get(before, "lint.preview") is True and _get(after, "lint.preview") is not True:
        problems.append("ruff.toml: lint.preview is off (selected preview rules stop)")
    ignored = ignored_codes(after) - ignored_codes(before)
    problems.extend(f"ruff.toml: ignores {code}" for code in sorted(ignored))
    old_ignores = ignored_per_file(before)
    for pattern, codes in sorted(ignored_per_file(after).items()):
        problems.extend(
            f"ruff.toml: per-file ignore {pattern!r} ignores {code}"
            for code in sorted(codes - old_ignores.get(pattern, set()))
        )
    excluded = {str(e) for k in RUFF_EXCLUDES for e in _list(_get(after, k))}
    problems.extend(
        f"ruff.toml: excludes {entry!r}"
        for entry in sorted(
            excluded - {str(e) for k in RUFF_EXCLUDES for e in _list(_get(before, k))}
        )
    )
    for section in ("lint.mccabe", "lint.pylint"):
        old_limits, new_limits = (
            _dict(_get(before, section)),
            _dict(_get(after, section)),
        )
        problems.extend(
            f"ruff.toml: {section}.{key} {limit} -> {new_limits.get(key)}"
            for key, limit in sorted(old_limits.items())
            if new_limits.get(key) is None or new_limits[key] > limit
        )
    banned = "lint.flake8-tidy-imports.banned-api"
    gone = set(_dict(_get(before, banned))) - set(_dict(_get(after, banned)))
    problems.extend(f"ruff.toml: {api} is no longer banned" for api in sorted(gone))
    problems.extend(_convention_problems(before, after))
    return problems


def _convention_problems(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> list[str]:
    """Report a change of the docstring convention (unset selects every D rule).

    Each convention switches off its own set of D rules, so a change to any
    other one loses rules.
    """
    key = "lint.pydocstyle.convention"
    old, new = _get(before, key), _get(after, key)
    if new in {old, None}:
        return []
    return [f"ruff.toml: {key} {old!r} -> {new!r}"]


def tsconfig_problems(change: Change) -> list[str]:
    """No option of the shared strictest TypeScript base changes or goes."""
    before, after = change.json("tsconfig.strictest.json")
    if before is None:
        return []
    old = _dict(before.get("compilerOptions"))
    new = _dict(_dict(after).get("compilerOptions"))
    return [
        f"tsconfig.strictest.json: {key} {value!r} -> {new.get(key)!r}"
        for key, value in sorted(old.items())
        if new.get(key) != value
    ]


_RULE_NAME = re.compile(
    r"""\bname:\s*["']([\w-]+)["']|\blayerRules\(\s*["']([\w-]+)["']"""
)
_WEAK_SEVERITY = re.compile(r"""\bseverity:\s*["'](?:warn|info|ignore)["']""")


def dependency_rule_problems(change: Change) -> list[str]:
    """dependency-cruiser keeps every rule, each an error."""
    path = ".dependency-cruiser.cjs"
    before, after = change.before.read(path), change.after.read(path)
    if before is None or after is None:
        return []

    def names(text: str) -> set[str]:
        return {a or b for a, b in _RULE_NAME.findall(text)}

    problems = [
        f"{path}: rule {name!r} is gone"
        for name in sorted(names(before) - names(after))
    ]
    if len(_WEAK_SEVERITY.findall(after)) > len(_WEAK_SEVERITY.findall(before)):
        problems.append(f"{path}: a rule is no longer an error")
    return problems


_STRING = re.compile(r"""["']([^"'\n]+)["']""")
_FLOOR = re.compile(r"\bfloor:\s*(\d+)")


def _mutate_entries(text: str) -> set[str]:
    start = text.find("mutate:")
    if start < 0:
        return set()
    end = text.find("],", start)
    return set(_STRING.findall(text[start:end]))


def stryker_problems(change: Change, configs: Iterable[str]) -> list[str]:
    """Stryker keeps every mutated module and its floor."""
    problems: list[str] = []
    for path in sorted(configs):
        before, after = change.before.read(path), change.after.read(path)
        if before is None:
            continue
        gone = _mutate_entries(before) - _mutate_entries(after or "")
        problems.extend(f"{path}: no longer mutates {entry}" for entry in sorted(gone))
        old, new = _FLOOR.search(before), _FLOOR.search(after or "")
        if old and (new is None or int(new.group(1)) < int(old.group(1))):
            problems.append(f"{path}: floor {old.group(1)} -> {new and new.group(1)}")
    return problems


def _module_of(project: str, mutant: str) -> str:
    """Return the source file a mutant of *project* mutates."""
    if ":" in mutant:  # Stryker: "src/api.ts:86:7 Mutator: ..."
        return f"{project}/{mutant.partition(':')[0]}"
    module = mutant.rpartition(".")[0]
    return f"{project}/{module.replace('.', '/')}.py"


def _mutation_setup_changed(change: Change, project: str) -> bool:
    """Whether the range changed what mutation testing of *project* mutates."""
    if project in PYTHON_PROJECTS:
        before, after = change.toml(f"{project}/pyproject.toml")
        return MUTMUT_LAUNCHER in change.changed or _get(before, "tool.mutmut") != (
            _get(after, "tool.mutmut")
        )
    return STRYKER_SETUP[project] in change.changed or any(
        STRYKER_SHARED.fullmatch(f) for f in change.changed
    )


def equivalent_problems(change: Change) -> list[str]:
    """Require a change of the module (or of the mutation setup) a new equivalent documents.

    New mutants come from changed code or from a mutation setup that now
    mutates more (``[tool.mutmut]``, the launcher; the project's own Stryker
    config, the shared one or the Stryker patch).
    """
    problems: list[str] = []
    for name, project in sorted(EQUIVALENTS.items()):
        path = f"{name}/mutation-equivalents.json"
        before, after = change.json(path)
        if before is None or _mutation_setup_changed(change, project):
            continue
        added = sorted(set(_dict(after)) - set(before))
        problems.extend(
            f"{path}: {mutant} is new, but {_module_of(project, mutant)} is unchanged"
            for mutant in added
            if _module_of(project, mutant) not in change.changed
        )
    return problems


def _constant(source: str | None, constant: str) -> ast.expr | None:
    """Return the value of a module-level assignment to *constant*, if any."""
    if source is None:
        return None
    for node in ast.parse(source).body:
        target = node.target if isinstance(node, ast.AnnAssign) else None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        value = getattr(node, "value", None)
        if isinstance(target, ast.Name) and target.id == constant and value:
            return cast("ast.expr", value)
    return None


def _allowed_names(source: str | None, constant: str) -> set[str]:
    """Return the first string of each entry of a module-level tuple or mapping."""
    value = _constant(source, constant)
    if value is None:
        return set()
    return {_first_string(item) for item in _items(value)} - {""}


def missing_allowlists(read: Callable[[str], str | None]) -> list[str]:
    """Return the ``ALLOWLISTS`` entries whose module no longer assigns them.

    A renamed constant would end its ratchet without any check failing.
    """
    return [
        f"{path}: no module-level {constant} (update ratchets.ALLOWLISTS)"
        for path, constant in ALLOWLISTS
        if _constant(read(path), constant) is None
    ]


def _items(value: ast.expr) -> list[ast.expr]:
    if isinstance(value, (ast.Tuple, ast.List, ast.Set)):
        return list(value.elts)
    if isinstance(value, ast.Dict):
        return [key for key in value.keys if key is not None]
    if isinstance(value, ast.Call) and value.args:
        return _items(value.args[0])
    return []


def _first_string(item: ast.expr) -> str:
    if isinstance(item, ast.Constant) and isinstance(item.value, str):
        return item.value
    if isinstance(item, ast.Call):
        for argument in [*item.args, *(k.value for k in item.keywords)]:
            text = _first_string(argument)
            if text:
                return text
    return ""


def allowlist_problems(change: Change, projects: Iterable[str]) -> list[str]:
    """Allowlists of the repository rules and the project tools may only shrink."""
    problems: list[str] = []
    for path, constant in ALLOWLISTS:
        before = change.before.read(path)
        if before is None:
            continue
        added = _allowed_names(change.after.read(path), constant) - _allowed_names(
            before, constant
        )
        problems.extend(
            f"{path}: {constant} allows {entry!r}" for entry in sorted(added)
        )
    for project in projects:
        path = f"{project}/pyproject.toml"
        before, after = change.toml(path)
        if not before:
            continue
        problems.extend(_list_problems(path, before, after))
    return problems


def _started(table: Mapping[str, Any], key: str) -> bool:
    """Whether the tool that *key* configures was configured at the base."""
    return _get(table, ".".join(key.split(".")[:2])) is not None


def _list_problems(
    path: str, before: Mapping[str, Any], after: Mapping[str, Any]
) -> list[str]:
    problems: list[str] = []
    for key in SHRINKING_LISTS:
        if not _started(before, key):
            continue
        added = set(_list(_get(after, key))) - set(_list(_get(before, key)))
        problems.extend(f"{path}: {key} adds {entry!r}" for entry in sorted(added))
    for key in GROWING_LISTS:
        gone = set(_list(_get(before, key))) - set(_list(_get(after, key)))
        problems.extend(f"{path}: {key} drops {entry!r}" for entry in sorted(gone))
    if not _started(before, "tool.deptry.per_rule_ignores"):
        return [*problems, *_pytest_problems(path, before, after)]
    old_ignores = _dict(_get(before, "tool.deptry.per_rule_ignores"))
    for rule, entries in sorted(
        _dict(_get(after, "tool.deptry.per_rule_ignores")).items()
    ):
        added = set(_list(entries)) - set(_list(old_ignores.get(rule)))
        problems.extend(f"{path}: deptry {rule} ignores {e!r}" for e in sorted(added))
    return [*problems, *_pytest_problems(path, before, after)]


def _pytest_problems(
    path: str, before: Mapping[str, Any], after: Mapping[str, Any]
) -> list[str]:
    old = _dict(_get(before, "tool.pytest.ini_options"))
    new = _dict(_get(after, "tool.pytest.ini_options"))
    old_filters = set(_list(old.get("filterwarnings")))
    new_filters = set(_list(new.get("filterwarnings")))
    problems = [
        f"{path}: filterwarnings adds {entry!r}"
        for entry in sorted(new_filters - old_filters - {"error"})
    ]
    if "error" in old_filters and "error" not in new_filters:
        problems.append(f"{path}: warnings no longer fail the tests")
    if old.get("xfail_strict") and not new.get("xfail_strict"):
        problems.append(f"{path}: xfail_strict is off")
    return problems


def pyprojects(files: Iterable[str]) -> list[str]:
    """Return the folders of the tracked ``pyproject.toml`` files below the root.

    Every Python project's Pyright settings, import contracts and tool lists
    are ratcheted, also those of a project that joins later.
    """
    suffix = "/pyproject.toml"
    return sorted({f.removesuffix(suffix) for f in files if f.endswith(suffix)})


def problems_of(change: Change) -> list[str]:
    """Every loosening from ``change.before`` to ``change.after``."""
    files = change.before.files | change.after.files
    projects = pyprojects(files)

    def below(folder: str, suffix: str) -> list[str]:
        return [
            PurePosixPath(f).name
            for f in files
            if f.startswith(folder)
            and f.endswith(suffix)
            and f.count("/") == folder.count("/")
        ]

    strykers = [f for f in files if re.fullmatch(r"stryker\.\w+\.config\.mjs", f)]
    return [
        *budget_problems(change, below("scripts/repo_rules/budgets/", ".json")),
        *floor_problems(
            change, "coverage", below("scripts/repo_rules/coverage/", ".json")
        ),
        *floor_problems(
            change, "mutation", below("scripts/repo_rules/mutation/", ".json")
        ),
        *pyright_problems(change, projects),
        *import_contract_problems(change, projects),
        *ruff_problems(change),
        *tsconfig_problems(change),
        *dependency_rule_problems(change),
        *stryker_problems(change, strykers),
        *equivalent_problems(change),
        *allowlist_problems(change, projects),
    ]


def relax_reasons(texts: Iterable[str]) -> list[str]:
    """Return the ``RATCHET-RELAX: <reason>`` lines of bodies or messages."""
    return [m.group("reason").strip() for text in texts for m in RELAX.finditer(text)]


def _git(*argv: str) -> str:
    git = shutil.which("git")
    if git is None:
        message = "the ratchet check needs git"
        raise RuntimeError(message)
    run = run_program([git, *argv], REPO_ROOT)
    if run.returncode != 0:
        message = f"git {' '.join(argv)}: {run.stderr.decode('utf-8', 'replace')}"
        raise RuntimeError(message)
    return run.stdout.decode("utf-8")


def _revision_tree(base: str) -> Tree:
    files = frozenset(_git("ls-tree", "-r", "--name-only", base).splitlines())

    def read(path: str) -> str | None:
        return _git("show", f"{base}:{path}") if path in files else None

    return Tree(read, files)


def _work_tree() -> Tree:
    files = frozenset(_git("ls-files").splitlines())

    def read(path: str) -> str | None:
        file = REPO_ROOT / path
        return file.read_text(encoding="utf-8") if file.is_file() else None

    return Tree(read, files)


def _base(requested: str | None) -> str:
    """Return the merge base of HEAD and the requested base, else origin/main or main.

    A push of a new branch names no previous commit (all zeros).
    """
    for candidate in (requested, "origin/main", "main"):
        if candidate and not set(candidate) <= {"0"}:
            try:
                return _git("merge-base", "HEAD", candidate).strip()
            except RuntimeError:
                continue
    return _git("rev-parse", "HEAD^").strip()


def main(argv: Sequence[str] | None = None) -> int:
    """Compare the working tree with the base; 1 on an unexplained loosening."""
    parser = argparse.ArgumentParser(description="Check the ratchets against a base.")
    parser.add_argument("--base", default=os.environ.get("RATCHET_BASE") or None)
    arguments = parser.parse_args(argv)
    base = _base(cast("str | None", arguments.base))
    changed = frozenset(_git("diff", "--name-only", base).splitlines())
    change = Change(_revision_tree(base), _work_tree(), changed)
    problems = problems_of(change)
    reasons = relax_reasons(
        [
            os.environ.get("RATCHET_RELAX", ""),
            _git("log", "--format=%B", f"{base}..HEAD"),
        ]
    )
    for problem in problems:
        sys.stdout.write(f"ratchet: {problem}\n")
    for reason in reasons:
        sys.stdout.write(f"RATCHET-RELAX: {reason}\n")
    sys.stdout.write(f"ratchets against {base[:12]}: {len(problems)} loosened\n")
    return 1 if problems and not reasons else 0


if __name__ == "__main__":
    raise SystemExit(main())
