"""Test layout of the Python projects: tests mirror the modules they test.

The projects are ``backend``, ``runner`` and ``push-proxy``. Each keeps its
tests in ``<project>/tests/`` and its sources in the roots of ``PROJECTS``
(backend: ``apps``, ``common``, ``config``, the deployment files
``systemd`` and ``entrypoint.sh``, ``manage.py``; runner: ``src``; push-proxy:
``push_proxy``).

Forward rule, every test file maps to an existing module or package:

* ``<project>/tests/<path>/test_<module>[_<aspect>].py`` tests the module
  ``<module>`` (a Python module, a script or data file it ships, or a package)
  of the source folder ``<path>`` mirrors: ``backend/<path>``,
  ``runner/src/<path>``, ``push-proxy/push_proxy/<path>`` (a script
  ``install-x.sh`` is the module ``install_x``); the longest module name that
  ``<module>[_<aspect>]`` equals or starts with (then ``_``) wins;
* tests of a property of a whole project (architecture, contracts, guest
  Python compatibility, generated-code drift) live in
  ``<project>/tests/project/`` and nowhere else;
* shared test code uses the names of ``HELPERS`` (``conftest.py``,
  ``__init__.py``, ``factories.py``, ``*_fixtures.py``, ``support/``
  folders); nothing else lives in ``tests/`` and no test lives outside it.

Reverse rule, every module with logic has a test at the expected place: a
Python module with a function or method whose body is more than a docstring,
``pass``, ``...``, ``raise NotImplementedError`` or a single return of a
constant needs a test file named after it. Out of scope are ``__init__.py``,
the backend's ``apps.py`` (AppConfig wiring), migrations and generated code
(``scope.py``), modules without logic (schemas, enums, constants, TypedDicts,
Protocols, models without methods) and the entry points of ``ENTRY_POINTS``,
each with a reason. An entry that excuses no file fails.
"""

from __future__ import annotations

import ast
import posixpath
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cached_property

from repo_rules import scope
from repo_rules.repository import count_lines, matches

_TEST_FILE = re.compile(r"test_(\w+)\.py")
# Files a test may be named after: Python modules and the scripts and data
# files a project ships next to them.
_MODULE_FILE = re.compile(r"\.(?:py|sh|ps1|cmd|json|xml)$")

TESTS = "tests/"
PROJECT_TESTS = "tests/project/"


@dataclass(frozen=True)
class Project:
    """A Python project, its source roots and the folder its tests mirror."""

    name: str
    roots: tuple[str, ...]
    mirrored: str

    def source_folder(self, test_folder: str) -> str:
        """Return the source folder a folder below ``tests/`` mirrors."""
        return posixpath.join(self.name, self.mirrored, test_folder).rstrip("/")

    def test_folder(self, source_folder: str) -> str:
        """Return the folder below ``tests/`` that mirrors a source folder."""
        base = posixpath.join(self.name, self.mirrored).rstrip("/")
        relative = posixpath.relpath(source_folder, base)
        return "" if relative == "." else relative

    def is_source(self, path: str) -> bool:
        """Return whether a path lies in one of the project's source roots."""
        return any(
            path == f"{self.name}/{root}" or path.startswith(f"{self.name}/{root}/")
            for root in self.roots
        )


PROJECTS: tuple[Project, ...] = (
    Project(
        "backend",
        ("apps", "common", "config", "systemd", "entrypoint.sh", "manage.py"),
        "",
    ),
    Project("runner", ("src",), "src"),
    Project("push-proxy", ("push_proxy",), "push_proxy"),
)


@dataclass(frozen=True)
class Entry:
    """A glob of tracked files with the reason the rule treats them specially."""

    pattern: str
    reason: str


HELPERS: tuple[Entry, ...] = (
    Entry("*/tests/**/__init__.py", "Test folders are packages (Ruff INP001)."),
    Entry("*/tests/**/conftest.py", "Fixtures pytest provides to a folder's tests."),
    Entry("*/tests/**/support/**", "Fakes and helpers shared by a project's tests."),
    Entry("*/tests/**/factories.py", "Model factories shared by an app's tests."),
    Entry("*/tests/**/*_fixtures.py", "Builders and fakes shared by a folder's tests."),
)

ENTRY_POINTS: tuple[Entry, ...] = (
    Entry(
        "backend/manage.py",
        "Django's command line: selects the settings module and hands argv to "
        "django.core.management; tests/config/test_settings.py covers the selection.",
    ),
)


def module_name(file_name: str) -> str:
    """Return the name a test uses for a file (``install-x.sh`` is ``install_x``)."""
    return file_name.split(".", 1)[0].replace("-", "_")


def project_of(path: str) -> Project | None:
    """Return the Python project a path belongs to."""
    return next((item for item in PROJECTS if path.startswith(f"{item.name}/")), None)


def _entry(path: str, entries: Iterable[Entry]) -> Entry | None:
    return next((entry for entry in entries if matches(path, entry.pattern)), None)


def is_helper(path: str) -> bool:
    """Return whether a path is shared test code with an allowed helper name."""
    return _entry(path, HELPERS) is not None


def _relative_to_tests(path: str) -> str | None:
    """Return a path below its project's ``tests/`` folder, or None outside it."""
    project = project_of(path)
    if project is None or not path.startswith(f"{project.name}/{TESTS}"):
        return None
    return path[len(project.name) + 1 + len(TESTS) :]


@dataclass(frozen=True)
class Subject:
    """The module a test file is named after."""

    folder: str
    name: str


def _longest(name: str, candidates: Iterable[str]) -> str | None:
    fitting = [
        candidate
        for candidate in candidates
        if name == candidate or name.startswith(candidate + "_")
    ]
    return max(fitting, key=len, default=None)


class Tree:
    """The tracked files of the Python projects and what the rule derives."""

    def __init__(self, texts: Mapping[str, str | None]) -> None:
        """Index the tracked files (``texts`` maps each path to its text)."""
        self.texts = texts
        self.paths = sorted(path for path in texts if project_of(path) is not None)

    @cached_property
    def sources(self) -> list[str]:
        """Return the files of the source roots a test may be named after."""
        return [
            path
            for path in self.paths
            if (project := project_of(path)) is not None
            and project.is_source(path)
            and _MODULE_FILE.search(path)
        ]

    @cached_property
    def modules(self) -> Mapping[str, frozenset[str]]:
        """Return source folder -> the names of its modules and packages."""
        found: defaultdict[str, set[str]] = defaultdict(set)
        for path in self.sources:
            folder, name = posixpath.split(path)
            found[folder].add(module_name(name))
            if path.endswith(".py"):
                while (parent := posixpath.dirname(folder)) and parent != folder:
                    found[parent].add(posixpath.basename(folder))
                    folder = parent
        return {folder: frozenset(names) for folder, names in found.items()}

    def subject(self, path: str) -> Subject | None:
        """Return the module a test file below ``tests/`` is named after."""
        project = project_of(path)
        relative = _relative_to_tests(path)
        if project is None or relative is None or relative.startswith("project/"):
            return None
        test_folder, base = posixpath.split(relative)
        match = _TEST_FILE.fullmatch(base)
        if match is None:
            return None
        folder = project.source_folder(test_folder)
        module = _longest(match.group(1), self.modules.get(folder, frozenset()))
        return None if module is None else Subject(folder, module)


def _test_problem(tree: Tree, path: str, project: Project) -> str | None:
    """Return why a Python file below ``tests/`` breaks the forward rule."""
    relative = path[len(project.name) + 1 + len(TESTS) :]
    test_folder, base = posixpath.split(relative)
    match = _TEST_FILE.fullmatch(base)
    if match is None:
        if is_helper(path):
            return None
        return (
            f"{path}: test code in {project.name}/{TESTS} is a test file "
            "test_<module>[_<aspect>].py or a named helper (conftest.py, "
            "factories.py, *_fixtures.py, support/)"
        )
    if relative.startswith("project/") or tree.subject(path) is not None:
        return None
    folder = project.source_folder(test_folder)
    return (
        f"{path}: no module {match.group(1)!r} in {folder}/; name a test "
        "test_<module>[_<aspect>].py after the module it tests, tests of the "
        f"whole project live in {project.name}/{PROJECT_TESTS}"
    )


def forward_problems(texts: Mapping[str, str | None]) -> list[str]:
    """Return every test file that maps to no module, and stray test code."""
    tree = Tree(texts)
    problems: list[str] = []
    for path in tree.paths:
        project = project_of(path)
        if project is None or not path.endswith(".py"):
            continue
        if _relative_to_tests(path) is not None:
            problem = _test_problem(tree, path, project)
            if problem is not None:
                problems.append(problem)
        elif _TEST_FILE.fullmatch(posixpath.basename(path)) or (
            posixpath.basename(path) == "conftest.py"
            and posixpath.dirname(path) != project.name
        ):
            problems.append(
                f"{path}: tests live in {project.name}/{TESTS}, mirroring the "
                "source tree"
            )
    return problems


# --- Reverse rule ---------------------------------------------------------


def _is_constant_return(statement: ast.stmt) -> bool:
    return isinstance(statement, ast.Return) and (
        statement.value is None or isinstance(statement.value, ast.Constant)
    )


def _is_abstract_raise(statement: ast.stmt) -> bool:
    if not isinstance(statement, ast.Raise) or statement.exc is None:
        return False
    error = statement.exc
    if isinstance(error, ast.Call):
        error = error.func
    return isinstance(error, ast.Name) and error.id == "NotImplementedError"


def body_has_logic(body: list[ast.stmt]) -> bool:
    """Return whether a function body is more than a declaration.

    Docstrings, ``...``, ``pass``, ``raise NotImplementedError`` and a single
    return of a constant declare an interface; anything else is logic.
    """
    statements = [
        statement
        for statement in body
        if not (
            isinstance(statement, ast.Expr)
            and isinstance(statement.value, ast.Constant)
        )
    ]
    if len(statements) != 1:
        return len(statements) > 1
    only = statements[0]
    return not (
        isinstance(only, ast.Pass)
        or _is_constant_return(only)
        or _is_abstract_raise(only)
    )


def logic_functions(source: str) -> int:
    """Return how many functions and methods of a module hold logic.

    A module that does not parse counts as one function with logic.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return 1
    return sum(
        1
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and body_has_logic(node.body)
    )


@dataclass(frozen=True)
class MissingTest:
    """A module with logic that has no test file at the expected place."""

    path: str
    expected: str
    functions: int
    lines: int

    @property
    def project(self) -> str:
        """Return the project of the module."""
        project = project_of(self.path)
        return "" if project is None else project.name

    @property
    def area(self) -> str:
        """Return the folder that groups the module in reports.

        The source root (``backend/apps/<app>``, ``backend/common``,
        ``runner/src``, ...) and at most one folder below it.
        """
        parts = posixpath.dirname(self.path).split("/")
        depth = 4 if parts[:2] == ["backend", "apps"] else 3
        return "/".join(parts[:depth])

    def __str__(self) -> str:
        """Return the problem line for the module."""
        return f"{self.path}: logic without a test; expected {self.expected}"


def _out_of_scope(path: str) -> bool:
    """Return whether the reverse rule never judges a source file."""
    name = posixpath.basename(path)
    return (
        name == "__init__.py"
        or matches(path, "backend/**/apps.py")
        or matches(path, "backend/**/migrations/**")
        or not scope.in_scope(path)
    )


def expected_test(path: str) -> str:
    """Return where the reverse rule expects a module's test file."""
    project = project_of(path)
    if project is None:
        return ""
    folder, name = posixpath.split(path)
    test_folder = posixpath.join(project.name, "tests", project.test_folder(folder))
    stem = name.removesuffix(".py")
    return f"{test_folder.rstrip('/')}/test_{stem}[_<aspect>].py"


class Coverage:
    """Which modules the test files of the tree are named after."""

    def __init__(self, tree: Tree) -> None:
        """Collect the subjects of every test file of *tree*."""
        self.subjects = {
            (subject.folder, subject.name)
            for path in tree.paths
            if (subject := tree.subject(path)) is not None
        }

    def covers(self, path: str) -> bool:
        """Return whether a test is named after the module of a file."""
        folder, name = posixpath.split(path)
        return (folder, module_name(name)) in self.subjects


def _candidates(tree: Tree) -> list[str]:
    """Return the Python source modules the reverse rule judges."""
    return [
        path
        for path in tree.sources
        if path.endswith(".py") and not _out_of_scope(path)
    ]


def missing_tests(
    texts: Mapping[str, str | None], entry_points: tuple[Entry, ...] = ENTRY_POINTS
) -> list[MissingTest]:
    """Return the modules with logic that have no test file at the expected place."""
    tree = Tree(texts)
    coverage = Coverage(tree)
    missing: list[MissingTest] = []
    for path in _candidates(tree):
        text = texts.get(path) or ""
        if coverage.covers(path) or _entry(path, entry_points) is not None:
            continue
        functions = logic_functions(text)
        if functions:
            missing.append(
                MissingTest(path, expected_test(path), functions, count_lines(text))
            )
    return missing


def entry_problems(
    texts: Mapping[str, str | None],
    helpers: tuple[Entry, ...] = HELPERS,
    entry_points: tuple[Entry, ...] = ENTRY_POINTS,
) -> list[str]:
    """Return list entries that are invalid, stale or excuse no file."""
    tree = Tree(texts)
    problems = [
        f"{entry.pattern}: stale helper entry, it matches no tracked file"
        for entry in helpers
        if not any(matches(path, entry.pattern) for path in tree.paths)
    ]
    coverage = Coverage(tree)
    candidates = _candidates(tree)
    for entry in entry_points:
        if not entry.reason.strip():
            problems.append(f"{entry.pattern}: an entry point needs a reason")
        excused = [
            path
            for path in candidates
            if matches(path, entry.pattern)
            and not coverage.covers(path)
            and logic_functions(texts.get(path) or "")
        ]
        if not excused:
            problems.append(
                f"{entry.pattern}: stale entry point, every file it matches has a "
                "test or no logic"
            )
    return problems
