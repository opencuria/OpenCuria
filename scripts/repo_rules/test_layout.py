"""Test layout of the Python projects: tests mirror the modules they test.

The projects are ``backend``, ``runner`` and ``push-proxy``. Each keeps its
tests in ``<project>/tests/`` and its sources in the roots of ``PROJECTS``
(backend: ``apps``, ``common``, ``config``, the deployment files
``systemd`` and ``entrypoint.sh``, ``manage.py``; runner: ``src``; push-proxy:
``push_proxy``).

Forward rule, every test file maps to an existing module or package:

* ``<project>/tests/<path>/test_<module>[_<aspect>].py`` tests the module
  ``<module>`` (a Python module, a shell script it ships, or a package below
  a top-level package) of the source folder ``<path>`` mirrors:
  ``backend/<path>``, ``runner/src/<path>``, ``push-proxy/push_proxy/<path>``
  (a script ``install-x.sh`` is the module ``install_x``); the longest module
  name that ``<module>[_<aspect>]`` equals or starts with (then ``_``) wins;
* tests of a property of a whole project (architecture, contracts, guest
  Python compatibility, generated-code drift) live in
  ``<project>/tests/project/`` and nowhere else;
* shared test code uses the names of ``HELPERS`` (``conftest.py``,
  ``__init__.py``, ``factories.py``, ``*_fixtures.py``, ``support/``
  folders); nothing else lives in ``tests/``, and no test, conftest,
  ``tests.py`` or other ``tests`` folder lives outside it.

Import rule, every test references the module it is named after:
``layout_imports.py``.

Reverse rule, every module with logic has a test at the expected place: a
Python module with a function or method whose body is more than a docstring,
``pass``, ``...``, ``raise NotImplementedError`` or a single return of a
constant, or with a decision outside its functions (run at import: an ``if``
other than ``if TYPE_CHECKING:``, a loop, ``try``, ``match``, a conditional
expression or a filtered comprehension), needs a test file named after it.
Out of scope are migrations and generated code (``scope.py``), modules
without logic (schemas, enums, constants, TypedDicts, Protocols, models
without methods), the entry points of ``ENTRY_POINTS``, each with a reason,
and wiring while it stays wiring: a package ``__init__.py`` without logic and
the backend's AppConfig modules (``apps/<app>/apps.py``, ``config/apps.py``)
that never decide (``ready()`` may import and connect). A package
``__init__.py`` with logic needs a test named after the package (a top-level
package takes none: move the logic into a module); an AppConfig module that
decides needs ``test_apps.py``. An entry that excuses no file fails.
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
from repo_rules.repository import count_lines, matches, python_body_has_logic

_TEST_FILE = re.compile(r"test_(\w+)\.py")
# Files a test may be named after: Python modules and the shell scripts a
# project ships next to them.
_MODULE_FILE = re.compile(r"\.(?:py|sh)$")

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

    @property
    def base(self) -> str:
        """Return the source folder ``tests/`` mirrors."""
        return self.source_folder("")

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
        """Return source folder -> the names of its modules and packages.

        A package is a subject in its parent folder, except the top-level
        packages of a project (``backend/apps``, ``runner/src/services``): a
        test of one of those tests the whole project and lives in
        ``tests/project/``.
        """
        found: defaultdict[str, set[str]] = defaultdict(set)
        for path in self.sources:
            folder, name = posixpath.split(path)
            found[folder].add(module_name(name))
            project = project_of(path)
            if project is None or not path.endswith(".py"):
                continue
            while (parent := posixpath.dirname(folder)).startswith(f"{project.base}/"):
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
        elif _is_stray_test_code(path, project):
            problems.append(
                f"{path}: tests live in {project.name}/{TESTS}, mirroring the "
                "source tree"
            )
    return problems


def _is_stray_test_code(path: str, project: Project) -> bool:
    """Return whether a file outside ``tests/`` is test code.

    Test files, a conftest below the project root, Django's ``tests.py`` and
    anything in another ``tests`` folder (also helper-only folders).
    """
    folder, name = posixpath.split(path)
    return bool(
        _TEST_FILE.fullmatch(name)
        or name == "tests.py"
        or (name == "conftest.py" and folder != project.name)
        or "tests" in folder.split("/")[1:]
    )


# --- Reverse rule ---------------------------------------------------------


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
        and python_body_has_logic(node.body)
    )


_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
_DECISIONS = (
    ast.If,
    ast.IfExp,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.Try,
    ast.TryStar,
    ast.Match,
)


def _type_checking(node: ast.AST) -> bool:
    """Return whether a node is ``if TYPE_CHECKING:`` (imports for the checker)."""
    if not isinstance(node, ast.If):
        return False
    test = node.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def decisions(nodes: Iterable[ast.AST], *, in_functions: bool) -> int:
    """Return the decisions of some nodes and everything below them.

    Branches other than ``if TYPE_CHECKING:``, loops, ``try``, ``match``,
    conditional expressions and filtered comprehensions; function bodies
    count only with *in_functions*.
    """
    count = 0
    for node in nodes:
        if isinstance(node, _FUNCTIONS) and not in_functions:
            continue
        if _type_checking(node):
            count += decisions(getattr(node, "orelse", []), in_functions=in_functions)
            continue
        if isinstance(node, _DECISIONS) or (
            isinstance(node, ast.comprehension) and node.ifs
        ):
            count += 1
        count += decisions(ast.iter_child_nodes(node), in_functions=in_functions)
    return count


def has_logic(source: str) -> bool:
    """Return whether a module needs a test.

    It has a function with logic or a decision outside its functions.
    """
    if logic_functions(source):
        return True
    return bool(decisions(ast.parse(source).body, in_functions=False))


def _is_wiring(path: str) -> bool:
    """Return whether a file is a package ``__init__.py`` or an AppConfig module."""
    return (
        posixpath.basename(path) == "__init__.py"
        or matches(path, "backend/apps/*/apps.py")
        or path == "backend/config/apps.py"
    )


def _still_wiring(path: str, source: str) -> bool:
    """Return whether a wiring module holds nothing a test would have to cover.

    A package ``__init__.py`` holds no logic; an AppConfig module never decides.
    """
    if posixpath.basename(path) == "__init__.py":
        return not has_logic(source)
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    return not decisions(tree.body, in_functions=True)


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
    return matches(path, "backend/**/migrations/**") or not scope.in_scope(path)


def _subject_of(path: str) -> tuple[str, str]:
    """Return the folder and name a test of a file is named after.

    A package ``__init__.py`` is its package, a subject of the parent folder.
    """
    folder, name = posixpath.split(path)
    if name == "__init__.py":
        return posixpath.split(folder)
    return folder, module_name(name)


def expected_test(path: str) -> str:
    """Return where the reverse rule expects a module's test file."""
    project = project_of(path)
    if project is None:
        return ""
    folder, stem = _subject_of(path)
    if posixpath.basename(path) == "__init__.py" and not folder.startswith(
        f"{project.base}/"
    ):
        return f"none: move the logic of the top-level package {stem} into a module"
    test_folder = posixpath.join(project.name, "tests", project.test_folder(folder))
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
        """Return whether a test is named after the module (or package) of a file."""
        return _subject_of(path) in self.subjects


def _candidates(tree: Tree) -> list[str]:
    """Return the Python source modules the reverse rule judges."""
    return [
        path
        for path in tree.sources
        if path.endswith(".py")
        and not _out_of_scope(path)
        and not (_is_wiring(path) and _still_wiring(path, tree.texts.get(path) or ""))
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
        if has_logic(text):
            missing.append(
                MissingTest(
                    path, expected_test(path), logic_functions(text), count_lines(text)
                )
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
            and has_logic(texts.get(path) or "")
        ]
        if not excused:
            problems.append(
                f"{entry.pattern}: stale entry point, every file it matches has a "
                "test or no logic"
            )
    return problems
