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

Import rule, every test references the module it is named after (like the
TypeScript rule): it imports the module or a name from it (``from pkg import
module`` too), names it in a string (a ``mock.patch`` target), imports a class
that inherits from one of the module's classes, or names the module's file
(a script it runs or a module it reads); directly or one step through a test
helper it imports or a ``conftest.py`` of its folders. A test of a package
references the package. A Django management command (``management/commands/
<name>.py``) is also referenced by its command name (``call_command("<name>")``),
the only name Django runs it by.

Reverse rule, every module with logic has a test at the expected place: a
Python module with a function or method whose body is more than a docstring,
``pass``, ``...``, ``raise NotImplementedError`` or a single return of a
constant needs a test file named after it. Out of scope are ``__init__.py``,
the backend's AppConfig modules (``apps/<app>/apps.py``, ``config/apps.py``:
Django wiring), migrations and generated code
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
        or matches(path, "backend/apps/*/apps.py")
        or path == "backend/config/apps.py"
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


# --- Import rule ----------------------------------------------------------


def import_name(project: Project, path: str) -> str:
    """Return the name a module or package path is imported by (``src.x.y``)."""
    relative = posixpath.relpath(path, project.name).removesuffix(".py")
    return relative.removesuffix("/__init__").replace("/", ".")


def _parse(source: str | None) -> ast.Module | None:
    try:
        return ast.parse(source or "")
    except SyntaxError:
        return None


def _absolute(node: ast.ImportFrom, package: str) -> str | None:
    """Return the module an import-from statement names, resolving dots."""
    if not node.level:
        return node.module
    parts = package.split(".")
    if not package or node.level > len(parts):
        return None
    base = ".".join(parts[: len(parts) - node.level + 1])
    return f"{base}.{node.module}" if node.module else base


def named_modules(tree: ast.Module, package: str = "") -> dict[str, str]:
    """Return every dotted name a module names, by the local name it binds.

    Imports bind their target (``from a import b`` binds ``b`` to ``a.b`` and
    also names ``a``); string constants (``mock.patch`` targets) bind nothing
    and are keyed by themselves.
    """
    names: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names[f"import {alias.name}"] = alias.name
                if alias.asname:
                    names[alias.asname] = alias.name
                else:
                    names.setdefault(alias.name.split(".")[0], alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            module = _absolute(node, package)
            if module is None:
                continue
            names[f"import {module}"] = module
            for alias in node.names:
                names[alias.asname or alias.name] = f"{module}.{alias.name}"
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            names[f"string {node.value}"] = node.value
    return names


def _dotted(expression: ast.expr) -> str | None:
    """Return ``a.b.C`` for a base class expression (subscripts dropped)."""
    if isinstance(expression, ast.Subscript):
        return _dotted(expression.value)
    if isinstance(expression, ast.Attribute):
        inner = _dotted(expression.value)
        return None if inner is None else f"{inner}.{expression.attr}"
    return expression.id if isinstance(expression, ast.Name) else None


class Classes:
    """The base classes of every class the source modules define."""

    def __init__(self, tree: Tree) -> None:
        """Index the classes of the Python source modules of *tree*."""
        self.bases: dict[str, set[str]] = defaultdict(set)
        for path in tree.sources:
            project = project_of(path)
            parsed = _parse(tree.texts.get(path)) if path.endswith(".py") else None
            if project is None or parsed is None:
                continue
            module = import_name(project, path)
            package = (
                module if path.endswith("__init__.py") else module.rpartition(".")[0]
            )
            names = named_modules(parsed, package)
            for local, target in names.items():
                if " " not in local:
                    # A re-export names the same class under this module.
                    self.bases[f"{module}.{local}"].add(target)
            for node in parsed.body:
                if isinstance(node, ast.ClassDef):
                    for base in filter(None, map(_dotted, node.bases)):
                        head, _, rest = base.partition(".")
                        target = names.get(head, f"{module}.{head}")
                        self.bases[f"{module}.{node.name}"].add(
                            f"{target}.{rest}" if rest else target
                        )

    def ancestors(self, name: str) -> set[str]:
        """Return the base classes (and re-export targets) of a class, transitively."""
        found: set[str] = set()
        pending = [name]
        while pending:
            for base in self.bases.get(pending.pop(), ()):
                if base not in found:
                    found.add(base)
                    pending.append(base)
        return found


def _helpers(tree: Tree, path: str, names: Iterable[str]) -> list[str]:
    """Return the test helpers a test imports and the conftests of its folders."""
    project = project_of(path)
    if project is None:
        return []
    helpers = []
    for name in names:
        if name.startswith("tests."):
            module = f"{project.name}/{name.replace('.', '/')}"
            helpers += [
                p for p in (f"{module}.py", f"{module}/__init__.py") if p in tree.texts
            ]
    folder = posixpath.dirname(path)
    while (
        folder.startswith(f"{project.name}/{TESTS}")
        or folder == f"{project.name}/tests"
    ):
        if f"{folder}/conftest.py" in tree.texts:
            helpers.append(f"{folder}/conftest.py")
        folder = posixpath.dirname(folder)
    return [helper for helper in helpers if helper != path]


def references(tree: Tree, classes: Classes, path: str) -> set[str]:
    """Return the dotted names a test reaches, one step through its helpers."""
    parsed = _parse(tree.texts.get(path))
    names = set(named_modules(parsed).values()) if parsed else set()
    for helper in _helpers(tree, path, names):
        helper_tree = _parse(tree.texts.get(helper))
        if helper_tree is not None:
            names |= set(named_modules(helper_tree).values())
    for name in list(names):
        names |= classes.ancestors(name)
    return names


# Django runs the module ``<app>/management/commands/<name>.py`` as ``<name>``.
_COMMANDS = "/management/commands"


def _reads_file(tree: Tree, path: str, subject: Subject) -> bool:
    """Return whether a test names its subject's file (a script it runs or reads).

    Only a string that is the file name or a path ending in it counts; a
    comment or a longer name containing it does not.
    """
    parsed = _parse(tree.texts.get(path))
    strings = {
        node.value
        for node in (ast.walk(parsed) if parsed else ())
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    return any(
        posixpath.dirname(source) == subject.folder
        and module_name(posixpath.basename(source)) == subject.name
        and any(
            text == posixpath.basename(source)
            or text.endswith("/" + posixpath.basename(source))
            for text in strings
        )
        for source in tree.sources
    )


def import_problems(texts: Mapping[str, str | None]) -> list[str]:
    """Return the test files that never reference the module they are named after."""
    tree = Tree(texts)
    classes = Classes(tree)
    problems: list[str] = []
    for path in tree.paths:
        project = project_of(path)
        subject = tree.subject(path)
        if project is None or subject is None or not path.endswith(".py"):
            continue
        target = import_name(project, posixpath.join(subject.folder, subject.name))
        reached = references(tree, classes, path)
        if any(name == target or name.startswith(f"{target}.") for name in reached):
            continue
        if subject.folder.endswith(_COMMANDS) and subject.name in reached:
            continue
        if not _reads_file(tree, path, subject):
            problems.append(
                f"{path}: does not import {target}, the module it is named after"
            )
    return problems
