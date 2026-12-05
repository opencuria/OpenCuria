"""Python the runner executes inside guests, checked against the oldest guest Python.

Guests run these programs with their system ``python3``; the oldest supported
guest (Ubuntu 20.04) has Python 3.8. ``guest_sites`` finds every place in the
runner sources that hands Python to a guest: argv lists naming a Python
interpreter (or an interpreter name outside such a list), shell strings running ``python3 -c``/``-``/``<`` (also in shipped
shell scripts) and module sources read via ``Path(module.__file__)``.
``site_programs`` resolves a site to its program text where the AST alone
determines it; ``tests.support.python38`` checks the programs.
"""

from __future__ import annotations

import ast
import functools
import importlib
import re
import shlex
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Literal

from tests.support.python38 import called_name

SRC = Path(__file__).resolve().parents[2] / "src"

_INTERPRETER = re.compile(r"(?:/usr/bin/)?python(?:3(?:\.\d+)?)?")
_SHELL_PYTHON = re.compile(
    r"\bpython(?:3(?:\.\d+)?)?\s+(?:-[A-Za-z]+\s+)*(?:-c\b|-(?:\s|$)|<)"
)
_SHELL_ASSETS = ("*.sh", "*.ps1")

_Scope = ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
_Function = ast.FunctionDef | ast.AsyncFunctionDef
SiteKind = Literal["argv", "interpreter", "shell", "source", "asset"]


class UnresolvedProgramError(Exception):
    """The AST alone does not determine the program a guest site runs."""


@dataclass(frozen=True)
class GuestProgram:
    """One Python program text a guest interpreter runs."""

    label: str
    source: str


@dataclass(frozen=True)
class _Place:
    """A module and the classes/functions around a node in it."""

    module: str
    relative: str
    scope: tuple[_Scope, ...]

    @property
    def id(self) -> str:
        qualname = ".".join(scope.name for scope in self.scope) or "<module>"
        return f"{self.relative}::{qualname}"

    @property
    def function(self) -> _Function | None:
        functions = [s for s in self.scope if not isinstance(s, ast.ClassDef)]
        return functions[-1] if functions else None


@dataclass(frozen=True)
class GuestSite:
    """A place in the runner sources that hands Python to a guest."""

    place: _Place
    kind: SiteKind
    node: ast.AST | None

    @property
    def id(self) -> str:
        """``<path below src>::<qualified scope>``, stable across line moves."""
        return self.place.id


@dataclass(frozen=True)
class _Module:
    name: str
    relative: str
    tree: ast.Module


@functools.cache
def _modules(root: Path) -> tuple[_Module, ...]:
    modules: list[_Module] = []
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root)
        if "generated" in relative.parts:
            continue
        parts = [root.name, *relative.with_suffix("").parts]
        if parts[-1] == "__init__":
            parts.pop()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        modules.append(_Module(".".join(parts), relative.as_posix(), tree))
    return tuple(modules)


def _scoped(
    node: ast.AST, scope: tuple[_Scope, ...] = ()
) -> Iterator[tuple[ast.AST, tuple[_Scope, ...]]]:
    for child in ast.iter_child_nodes(node):
        yield child, scope
        inner = scope
        if isinstance(child, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            inner = (*scope, child)
        yield from _scoped(child, inner)


def _string(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


@dataclass(frozen=True)
class _StringRoles:
    """Strings that are no program on their own, by why."""

    #: Docstrings and f-string fragments.
    inert: set[ast.AST]
    #: Elements of list and tuple displays (judged with their display).
    listed: set[ast.AST]


def _string_roles(tree: ast.Module) -> _StringRoles:
    roles = _StringRoles(set(), set())
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            roles.inert.update(node.values)
        if isinstance(node, ast.List | ast.Tuple):
            roles.listed.update(node.elts)
        if isinstance(node, ast.Module | _Scope) and isinstance(node.body[0], ast.Expr):
            roles.inert.add(node.body[0].value)
    return roles


def _is_interpreter(node: ast.AST) -> bool:
    return _INTERPRETER.fullmatch(_string(node) or "") is not None


def _joined_text(node: ast.JoinedStr) -> str:
    return "".join(_string(part) or " " for part in node.values)


def _source_target(node: ast.AST) -> ast.expr | None:
    """``X`` of ``Path(X).read_text()`` for ``__file__`` or ``module.__file__``."""
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
        return None
    reader = node.func.value
    if node.func.attr != "read_text" or not isinstance(reader, ast.Call):
        return None
    if not isinstance(reader.func, ast.Name) or reader.func.id != "Path":
        return None
    target = reader.args[0] if len(reader.args) == 1 else None
    if isinstance(target, ast.Name) and target.id == "__file__":
        return target
    if isinstance(target, ast.Attribute) and target.attr == "__file__":
        return target if isinstance(target.value, ast.Name) else None
    return None


def _site_kind(node: ast.AST, roles: _StringRoles) -> SiteKind | None:
    if isinstance(node, ast.List | ast.Tuple) and any(map(_is_interpreter, node.elts)):
        return "argv"
    if _is_interpreter(node) and node not in roles.listed:
        return "interpreter"
    text = _joined_text(node) if isinstance(node, ast.JoinedStr) else _string(node)
    if text is not None and node not in roles.inert and _SHELL_PYTHON.search(text):
        return "shell"
    return "source" if _source_target(node) is not None else None


def guest_sites(root: Path = SRC) -> list[GuestSite]:
    """Every place below *root* that hands Python to a guest interpreter."""
    sites: list[GuestSite] = []
    for module in _modules(root):
        roles = _string_roles(module.tree)
        for node, scope in _scoped(module.tree):
            kind = _site_kind(node, roles)
            if kind is not None:
                place = _Place(module.name, module.relative, scope)
                sites.append(GuestSite(place, kind, node))
    for pattern in _SHELL_ASSETS:
        for path in sorted(root.rglob(pattern)):
            if _SHELL_PYTHON.search(path.read_text(encoding="utf-8")):
                place = _Place("", path.relative_to(root).as_posix(), ())
                sites.append(GuestSite(place, "asset", None))
    return sites


def _code_index(items: Sequence[str | None], interpreter: int) -> int | None:
    """Index of the program behind ``-c`` (after flags) for the interpreter."""
    for index in range(interpreter + 1, len(items) - 1):
        item = items[index]
        if item == "-c":
            return index + 1
        if item is None or not item.startswith("-"):
            return None
    return None


def shell_python_programs(command: str) -> list[str]:
    """Programs a shell command runs with ``python3 -c``; others are unresolved."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    tokens = list(lexer)
    programs: list[str] = []
    for index, token in enumerate(tokens):
        code = _code_index(tokens, index) if _INTERPRETER.fullmatch(token) else None
        if code is not None:
            programs.append(tokens[code])
    if len(programs) != len(_SHELL_PYTHON.findall(command)):
        raise UnresolvedProgramError("a shell interpreter runs no -c program")
    return programs


def site_programs(site: GuestSite, root: Path = SRC) -> list[GuestProgram]:
    """Resolve *site* to the programs it runs, from the AST and module values."""
    resolver = _Resolver(_modules(root))
    node = site.node
    if site.kind == "argv" and isinstance(node, ast.List | ast.Tuple):
        return resolver.argv(node, site.place)
    if site.kind == "shell" and node is not None and (text := _string(node)):
        label = f"{site.id}:{getattr(node, 'lineno', 0)}"
        codes = enumerate(shell_python_programs(text))
        return [GuestProgram(f"{label}[{index}]", code) for index, code in codes]
    if site.kind == "source" and node is not None:
        return [resolver.module_source(node, site.place.module)]
    raise UnresolvedProgramError(f"{site.id}: computed {site.kind} program")


@dataclass(frozen=True)
class _Call:
    node: ast.Call
    place: _Place


class _Resolver:
    def __init__(self, modules: tuple[_Module, ...]) -> None:
        self._modules = modules

    def argv(self, node: ast.List | ast.Tuple, place: _Place) -> list[GuestProgram]:
        items = [_string(element) for element in node.elts]
        programs: list[GuestProgram] = []
        for index, element in enumerate(node.elts):
            if not _is_interpreter(element):
                continue
            code = _code_index(items, index)
            if code is None:
                raise UnresolvedProgramError(f"{place.id}: interpreter without -c")
            programs.extend(self.expression(node.elts[code], place))
        return programs

    def expression(self, node: ast.AST, place: _Place) -> list[GuestProgram]:
        if (text := _string(node)) is not None:
            return [GuestProgram(f"{place.id}:{getattr(node, 'lineno', 0)}", text)]
        if _source_target(node) is not None:
            return [self.module_source(node, place.module)]
        if isinstance(node, ast.Name):
            return self.name(node.id, place)
        raise UnresolvedProgramError(f"{place.id}: {ast.unparse(node)}")

    def name(self, name: str, place: _Place) -> list[GuestProgram]:
        function = place.function
        if function is not None:
            if (value := _local_value(function, name, place)) is not None:
                return self.expression(value, place)
            if name in _parameters(function):
                return self.arguments(function, name, place)
        value: object = getattr(importlib.import_module(place.module), name, None)
        if not isinstance(value, str):
            raise UnresolvedProgramError(f"{place.id}: {name} is not a string")
        return [GuestProgram(f"{place.module}.{name}", value)]

    def arguments(
        self, function: _Function, name: str, place: _Place
    ) -> list[GuestProgram]:
        calls = list(self._calls(function.name))
        if not calls:
            raise UnresolvedProgramError(f"{place.id}: no caller passes {name}")
        programs: list[GuestProgram] = []
        for call in calls:
            argument = _argument(function, name, call)
            programs.extend(self.expression(argument, call.place))
        return programs

    def module_source(self, node: ast.AST, module_name: str) -> GuestProgram:
        target = _source_target(node)
        module: object = importlib.import_module(module_name)
        if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name):
            module = getattr(module, target.value.id, None)
        if not isinstance(module, ModuleType) or module.__file__ is None:
            raise UnresolvedProgramError(f"{module_name}: no module source")
        source = Path(module.__file__).read_text(encoding="utf-8")
        return GuestProgram(module.__name__, source)

    def _calls(self, name: str) -> Iterator[_Call]:
        for module in self._modules:
            for node, scope in _scoped(module.tree):
                if isinstance(node, ast.Call) and called_name(node.func) == name:
                    yield _Call(node, _Place(module.name, module.relative, scope))


def _function_nodes(function: _Function) -> Iterator[ast.AST]:
    pending: list[ast.AST] = list(function.body)
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            pending.extend(ast.iter_child_nodes(node))


def _local_value(function: _Function, name: str, place: _Place) -> ast.expr | None:
    """The value of the one plain assignment that binds local *name*, if local."""
    nodes = list(_function_nodes(function))
    stores = [
        node
        for node in nodes
        if isinstance(node, ast.Name)
        and node.id == name
        and not isinstance(node.ctx, ast.Load)
    ]
    values = [
        node.value
        for node in nodes
        if isinstance(node, ast.Assign)
        and [_target_name(target) for target in node.targets] == [name]
    ]
    if not stores:
        return None
    if len(stores) != 1 or len(values) != 1:
        raise UnresolvedProgramError(f"{place.id}: {name} has several bindings")
    return values[0]


def _target_name(target: ast.expr) -> str | None:
    return target.id if isinstance(target, ast.Name) else None


def _parameters(function: _Function) -> list[str]:
    arguments = function.args
    return [a.arg for a in (*arguments.posonlyargs, *arguments.args)]


def _argument(function: _Function, name: str, call: _Call) -> ast.expr:
    for keyword in call.node.keywords:
        if keyword.arg == name:
            return keyword.value
    parameters = _parameters(function)
    position = parameters.index(name) - (parameters[:1] in (["self"], ["cls"]))
    if position >= len(call.node.args):
        raise UnresolvedProgramError(f"{call.place.id}: {name} is not passed")
    return call.node.args[position]
