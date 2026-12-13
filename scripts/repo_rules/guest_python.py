"""Places that hand Python to a guest interpreter, and the programs they run.

``guest_sites`` finds every place below a source root that hands Python to a
guest: argv lists naming a Python interpreter (or an interpreter name outside
such a list), shell strings running ``python3 -c``/``-``/``<`` (also in shipped
shell scripts) and module sources read via ``Path(module.__file__)``.
``site_programs`` resolves a site to its program text where the AST determines
it: literals, module constants (also across imports, f-strings and string
concatenation), the callers of a program parameter and module sources. Values
only an import can tell come from the imported module where the caller allows
it (``import_values``; the runner's tests do, this package's own checks never
import project code). ``repo_rules.python38`` checks the programs.
"""

from __future__ import annotations

import ast
import functools
import importlib
import re
import shlex
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Literal

from repo_rules.python38 import called_name

_INTERPRETER = re.compile(r"(?:/usr/bin/)?python(?:3(?:\.\d+)?)?")
_SHELL_PYTHON = re.compile(
    r"\bpython(?:3(?:\.\d+)?)?\s+(?:-[A-Za-z]+\s+)*(?:-c\b|-(?:\s|$)|<)"
)
#: A program fed to ``python3 -`` as a quoted (unexpanded) here-document.
_HEREDOC = re.compile(
    r"\bpython(?:3(?:\.\d+)?)?\s+(?:-[A-Za-z]+\s+)*-\s*<<-?\s*(['\"])(\w+)\1[^\n]*\n"
    r"(.*?)\n\2[ \t]*$",
    re.DOTALL | re.MULTILINE,
)
_SHELL_ASSETS = ("*.sh", "*.ps1")

_Scope = ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
_Function = ast.FunctionDef | ast.AsyncFunctionDef
SiteKind = Literal["argv", "args", "interpreter", "shell", "source", "asset"]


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
    path: Path


@functools.cache
def module_tree(root: Path) -> tuple[_Module, ...]:
    """Return the parsed Python modules below *root*, named from its folder."""
    modules: list[_Module] = []
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root)
        if {"generated", "migrations", "__pycache__"} & set(relative.parts):
            continue
        parts = [root.name, *relative.with_suffix("").parts]
        if parts[-1] == "__init__":
            parts.pop()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        modules.append(_Module(".".join(parts), relative.as_posix(), tree, path))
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
        body = node.body if isinstance(node, ast.Module | _Scope) else []
        if body and isinstance(body[0], ast.Expr):
            roles.inert.add(body[0].value)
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


#: Interpreter flags that mark a list as Python's own arguments (a shell's
#: ``["-c", script]`` and Codex's ``["-c", "key=value"]`` have none).
_PYTHON_FLAGS = frozenset({"-B", "-E", "-I", "-O", "-OO", "-S", "-q", "-s", "-u"})


def _python_args(node: ast.List | ast.Tuple) -> bool:
    """Whether *node* is Python's arguments: its flags, ``-c`` and a program.

    Such lists go to an interpreter named elsewhere (``native_python``). A
    list of only ``-c`` and a program is indistinguishable from a shell's.
    """
    items = [_string(element) for element in node.elts]
    code = _code_index(items, -1)
    return code is not None and code > 1 and items[0] in _PYTHON_FLAGS


def _site_kind(node: ast.AST, roles: _StringRoles) -> SiteKind | None:
    if isinstance(node, ast.List | ast.Tuple):
        if any(map(_is_interpreter, node.elts)):
            return "argv"
        if _python_args(node):
            return "args"
    if _is_interpreter(node) and node not in roles.listed:
        return "interpreter"
    text = _joined_text(node) if isinstance(node, ast.JoinedStr) else _string(node)
    if text is not None and node not in roles.inert and _SHELL_PYTHON.search(text):
        return "shell"
    return "source" if _source_target(node) is not None else None


def guest_sites(root: Path) -> list[GuestSite]:
    """Every place below *root* that hands Python to a guest interpreter."""
    sites: list[GuestSite] = []
    for module in module_tree(root):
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
    """Return what a shell command runs with ``python3 -c`` or ``python3 - <<'TAG'``.

    Any other Python it starts (an unquoted here-document, a redirected file)
    is unresolved.
    """
    programs = [match.group(3) for match in _HEREDOC.finditer(command)]
    rest = _HEREDOC.sub("", command)
    lexer = shlex.shlex(rest, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    tokens = list(lexer)
    for index, token in enumerate(tokens):
        code = _code_index(tokens, index) if _INTERPRETER.fullmatch(token) else None
        if code is not None:
            programs.append(tokens[code])
    if len(programs) != len(_SHELL_PYTHON.findall(command)):
        raise UnresolvedProgramError("a shell interpreter runs no -c program")
    return programs


def site_programs(
    site: GuestSite, root: Path, *, import_values: bool = False
) -> list[GuestProgram]:
    """Resolve *site* to the programs it runs, from the AST (and module values)."""
    resolver = _Resolver(module_tree(root), import_values=import_values)
    node = site.node
    if site.kind == "argv" and isinstance(node, ast.List | ast.Tuple):
        return resolver.argv(node, site.place)
    if site.kind == "args" and isinstance(node, ast.List | ast.Tuple):
        return resolver.args(node, site.place)
    if site.kind == "asset":
        text = (root / site.place.relative).read_text(encoding="utf-8")
        codes = enumerate(shell_python_programs(text))
        return [GuestProgram(f"{site.id}[{index}]", code) for index, code in codes]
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
    def __init__(self, modules: tuple[_Module, ...], *, import_values: bool) -> None:
        self._modules = modules
        self._constants = ModuleConstants(modules)
        self._import_values = import_values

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

    def args(self, node: ast.List | ast.Tuple, place: _Place) -> list[GuestProgram]:
        code = _code_index([_string(element) for element in node.elts], -1)
        if code is None:
            raise UnresolvedProgramError(f"{place.id}: arguments without -c")
        return self.expression(node.elts[code], place)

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
        value = self._constants.value(place.module, name)
        if value is None and self._import_values:
            value = getattr(importlib.import_module(place.module), name, None)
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
        source_module = self._constants.source_module(module_name, target)
        if source_module is not None:
            source = source_module.path.read_text(encoding="utf-8")
            return GuestProgram(source_module.name, source)
        if not self._import_values:
            raise UnresolvedProgramError(f"{module_name}: no module source")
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
    """Return the value of the one plain assignment of local *name*, if local."""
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


_Value = str | int
_BINARY: dict[type[ast.operator], Callable[[Any, Any], _Value]] = {
    ast.Add: lambda left, right: left + right,
    ast.Sub: lambda left, right: left - right,
    ast.Mult: lambda left, right: left * right,
    ast.FloorDiv: lambda left, right: left // right,
}


def _binary(operator: ast.operator, left: _Value, right: _Value) -> _Value | None:
    """``left <op> right`` for two ints or (``+`` only) two strings."""
    apply = _BINARY.get(type(operator))
    both_ints = isinstance(left, int) and isinstance(right, int)
    both_strings = isinstance(left, str) and isinstance(right, str)
    if apply is None or not (both_ints or (both_strings and apply is _BINARY[ast.Add])):
        return None
    return apply(left, right)


class ModuleConstants:
    """Module-level string and int constants, evaluated from the AST alone.

    A constant is a module's one binding of a name to a literal, another
    constant (also one imported with ``from <module> import <name>``), an
    f-string of constants or ``+ - * //`` of constants. Anything else is not a
    constant (None).
    """

    def __init__(self, modules: Sequence[_Module]) -> None:
        self._modules = {module.name: module for module in modules}

    def value(self, module_name: str, name: str) -> _Value | None:
        """Return the value of *name* in *module_name*, if it is a constant."""
        return self._value(module_name, name, frozenset())

    def source_module(
        self, module_name: str, target: ast.expr | None
    ) -> _Module | None:
        """Return the module whose source ``Path(<target>).read_text()`` reads."""
        if isinstance(target, ast.Name):
            return self._modules.get(module_name)
        if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name):
            module = self._modules.get(module_name)
            imported = _imported_module(module, target.value.id) if module else None
            return self._modules.get(imported or "")
        return None

    def _value(
        self, module_name: str, name: str, seen: frozenset[tuple[str, str]]
    ) -> _Value | None:
        module = self._modules.get(module_name)
        if module is None or (module_name, name) in seen:
            return None
        bindings = list(_module_bindings(module.tree, name))
        if len(bindings) != 1:
            return None
        binding, inner = bindings[0], seen | {(module_name, name)}
        if isinstance(binding, ast.alias):
            statement = _import_of(module, binding)
            source = _from_module(module, statement) if statement else ""
            return self._value(source, binding.name, inner)
        return self._evaluate(binding, module_name, inner)

    def _evaluate(
        self, node: ast.expr, module_name: str, seen: frozenset[tuple[str, str]]
    ) -> _Value | None:
        if isinstance(node, ast.Constant):
            value: object = node.value
            return (
                value
                if isinstance(value, str | int)
                and value is not True
                and value is not False
                else None
            )
        if isinstance(node, ast.Name):
            return self._value(module_name, node.id, seen)
        if isinstance(node, ast.BinOp):
            left = self._evaluate(node.left, module_name, seen)
            right = self._evaluate(node.right, module_name, seen)
            if left is None or right is None:
                return None
            return _binary(node.op, left, right)
        if isinstance(node, ast.JoinedStr):
            return self._joined(node, module_name, seen)
        return None

    def _joined(
        self, node: ast.JoinedStr, module_name: str, seen: frozenset[tuple[str, str]]
    ) -> str | None:
        parts: list[str] = []
        for part in node.values:
            if isinstance(part, ast.FormattedValue):
                if part.conversion != -1 or part.format_spec is not None:
                    return None
                value = self._evaluate(part.value, module_name, seen)
            else:
                value = self._evaluate(part, module_name, seen)
            if value is None:
                return None
            parts.append(str(value))
        return "".join(parts)


def _module_bindings(tree: ast.Module, name: str) -> Iterator[ast.expr | ast.alias]:
    """Yield the values bound to *name* at module level (an alias for an import)."""
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            if [_target_name(target) for target in statement.targets] == [name]:
                yield statement.value
        elif isinstance(statement, ast.AnnAssign):
            if _target_name(statement.target) == name and statement.value is not None:
                yield statement.value
        elif isinstance(statement, ast.ImportFrom):
            yield from (
                alias
                for alias in statement.names
                if (alias.asname or alias.name) == name
            )


def _from_module(module: _Module, statement: ast.ImportFrom) -> str:
    """Return the absolute name of the module a ``from`` import names."""
    if not statement.level:
        return statement.module or ""
    package = module.name.split(".")
    if not module.relative.endswith("__init__.py"):
        package.pop()
    base = package[: len(package) - statement.level + 1]
    return ".".join([*base, *([statement.module] if statement.module else [])])


def _import_of(module: _Module, alias: ast.alias) -> ast.ImportFrom | None:
    """Return the ``from`` import statement that binds *alias*."""
    for statement in module.tree.body:
        if isinstance(statement, ast.ImportFrom) and alias in statement.names:
            return statement
    return None


def _imported_module(module: _Module, local: str) -> str | None:
    """Return the module a module-level import binds to the name *local*."""
    for statement in module.tree.body:
        if isinstance(statement, ast.ImportFrom):
            for alias in statement.names:
                if (alias.asname or alias.name) == local:
                    return f"{_from_module(module, statement)}.{alias.name}"
        elif isinstance(statement, ast.Import):
            for alias in statement.names:
                if alias.asname == local:
                    return alias.name
    return None
