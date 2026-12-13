"""Import rule of the Python test layout: a test references its module.

Every test file named after a module (``test_layout.py``, forward rule)
references that module, like the TypeScript rule: it imports the module or a
name from it (``from pkg import module`` too), names it in a string (a
``mock.patch`` target), imports a class that inherits from one of the module's
classes, or names the module's file (a script it runs or a module it reads);
directly, one step through a test helper it imports, or through a fixture it
requests from a ``conftest.py`` of its folders (the fixture's code, the
conftest's functions it calls and the fixtures it requests in turn). What a
conftest imports for other tests, or an autouse fixture the test never names,
does not count. A test of a package references the package. A Django
management command (``management/commands/<name>.py``) is also referenced by
its command name (``call_command("<name>")``), the only name Django runs it by.
"""

from __future__ import annotations

import ast
import posixpath
from collections import defaultdict
from collections.abc import Iterable, Mapping

from repo_rules.test_layout import (
    TESTS,
    Project,
    Subject,
    Tree,
    module_name,
    project_of,
)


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
    """Return the test helpers a test imports."""
    project = project_of(path)
    if project is None:
        return []
    helpers: list[str] = []
    for name in names:
        if name.startswith("tests."):
            module = f"{project.name}/{name.replace('.', '/')}"
            helpers += [
                p for p in (f"{module}.py", f"{module}/__init__.py") if p in tree.texts
            ]
    return [helper for helper in helpers if helper != path]


def _conftests(tree: Tree, path: str) -> list[str]:
    """Return the conftests of a test's folders, nearest first."""
    project = project_of(path)
    if project is None:
        return []
    found: list[str] = []
    folder = posixpath.dirname(path)
    while (
        folder.startswith(f"{project.name}/{TESTS}")
        or folder == f"{project.name}/tests"
    ):
        if f"{folder}/conftest.py" in tree.texts:
            found.append(f"{folder}/conftest.py")
        folder = posixpath.dirname(folder)
    return [conftest for conftest in found if conftest != path]


def _fixture_name(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    """Return the name a pytest fixture is requested by, None for other functions.

    ``@pytest.fixture`` and ``@pytest.fixture(...)``; ``name=`` renames it.
    """
    for item in node.decorator_list:
        call = item if isinstance(item, ast.Call) else None
        target = call.func if call else item
        if (_dotted(target) or "").rpartition(".")[2] != "fixture":
            continue
        for keyword in call.keywords if call else ():
            if keyword.arg == "name" and isinstance(keyword.value, ast.Constant):
                return str(keyword.value.value)
        return node.name
    return None


def _bound_names(node: ast.stmt) -> list[str]:
    """Return the names a top-level statement of a conftest defines."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, ast.AnnAssign):
        targets = [node.target]
    else:
        return []
    return [
        name.id
        for target in targets
        for name in ast.walk(target)
        if isinstance(name, ast.Name)
    ]


class Conftest:
    """The fixtures of a ``conftest.py`` and what each of them reaches."""

    def __init__(self, source: str | None) -> None:
        """Index the top-level code and the import bindings of a conftest."""
        tree = _parse(source) or ast.Module(body=[], type_ignores=[])
        self.bindings = {
            local: target
            for local, target in named_modules(tree).items()
            if " " not in local
        }
        self.symbols: dict[str, ast.stmt] = {}
        # requested name -> the fixture function
        self.fixtures: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
        for node in tree.body:
            for name in _bound_names(node):
                self.symbols[name] = node
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fixture = _fixture_name(node)
                if fixture is not None:
                    self.fixtures[fixture] = node

    def reach(self, fixture: str) -> tuple[set[str], set[str]]:
        """Return the dotted names a fixture reaches and the fixtures it requests.

        The fixture's code counts with the conftest functions, classes and
        constants it uses, transitively.
        """
        node = self.fixtures[fixture]
        arguments = node.args
        requested = {
            item.arg
            for item in (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs)
        }
        names: set[str] = set()
        seen: set[int] = set()
        pending: list[ast.stmt] = [node]
        while pending:
            statement = pending.pop()
            if id(statement) in seen:
                continue
            seen.add(id(statement))
            for item in ast.walk(statement):
                if isinstance(item, ast.Name) and item.id in self.symbols:
                    pending.append(self.symbols[item.id])
                elif isinstance(item, ast.Name) and item.id in self.bindings:
                    names.add(self.bindings[item.id])
                elif isinstance(item, ast.Constant) and isinstance(item.value, str):
                    names.add(item.value)
        return names, requested


#: Calls whose string arguments name fixtures.
_FIXTURE_CALLS = frozenset({"usefixtures", "getfixturevalue"})


def _strings(nodes: Iterable[ast.expr]) -> set[str]:
    return {
        node.value
        for node in nodes
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }


def _call_requests(call: ast.Call) -> set[str]:
    """Return the fixture names a call requests.

    ``usefixtures`` and ``getfixturevalue`` name them in their arguments, an
    indirect ``parametrize`` in its argument names.
    """
    func = call.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    if name in _FIXTURE_CALLS:
        return _strings(call.args)
    indirect = any(keyword.arg == "indirect" for keyword in call.keywords)
    if name == "parametrize" and indirect and call.args:
        return {
            part.strip() for text in _strings(call.args[:1]) for part in text.split(",")
        }
    return set()


def _requested(tree: ast.Module) -> set[str]:
    """Return the fixture names a test module requests.

    The parameters of its functions, the names ``usefixtures`` and
    ``request.getfixturevalue`` take and those of indirect parametrization;
    another string that equals a fixture name requests nothing.
    """
    names: set[str] = set()
    for item in ast.walk(tree):
        if isinstance(item, ast.arg):
            names.add(item.arg)
        elif isinstance(item, ast.Call):
            names |= _call_requests(item)
    return names


class Fixtures:
    """What the conftest fixtures a test requests reach (conftests parsed once)."""

    def __init__(self, tree: Tree) -> None:
        """Serve the conftests of *tree*."""
        self.tree = tree
        self.parsed: dict[str, Conftest] = {}

    def conftest(self, path: str) -> Conftest:
        """Return a parsed conftest."""
        if path not in self.parsed:
            self.parsed[path] = Conftest(self.tree.texts.get(path))
        return self.parsed[path]

    def reached(self, path: str, test: ast.Module) -> set[str]:
        """Return the dotted names of the conftest fixtures a test requests.

        Pytest takes a fixture from the nearest conftest that defines it; the
        fixtures that one requests are looked up the same way.
        """
        chain = [self.conftest(conftest) for conftest in _conftests(self.tree, path)]
        names: set[str] = set()
        seen: set[str] = set()
        pending = sorted(_requested(test))
        while pending:
            fixture = pending.pop()
            if fixture in seen:
                continue
            seen.add(fixture)
            owner = next((item for item in chain if fixture in item.fixtures), None)
            if owner is not None:
                reached, requested = owner.reach(fixture)
                names |= reached
                pending += sorted(requested)
        return names


def references(tree: Tree, classes: Classes, path: str, fixtures: Fixtures) -> set[str]:
    """Return the dotted names a test reaches (helpers one step, requested fixtures)."""
    parsed = _parse(tree.texts.get(path))
    if parsed is None:
        return set()
    names = set(named_modules(parsed).values())
    for helper in _helpers(tree, path, names):
        helper_tree = _parse(tree.texts.get(helper))
        if helper_tree is not None:
            names |= set(named_modules(helper_tree).values())
    names |= fixtures.reached(path, parsed)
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
    fixtures = Fixtures(tree)
    problems: list[str] = []
    for path in tree.paths:
        project = project_of(path)
        subject = tree.subject(path)
        if project is None or subject is None or not path.endswith(".py"):
            continue
        target = import_name(project, posixpath.join(subject.folder, subject.name))
        reached = references(tree, classes, path, fixtures)
        if any(name == target or name.startswith(f"{target}.") for name in reached):
            continue
        if subject.folder.endswith(_COMMANDS) and subject.name in reached:
            continue
        if not _reads_file(tree, path, subject):
            problems.append(
                f"{path}: does not import {target}, the module it is named after"
            )
    return problems
