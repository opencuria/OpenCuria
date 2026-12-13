"""Keyword-option TypedDicts document every key and its default.

SPEC section 2 sanctions ``**options: Unpack[SomeTypedDict]`` on a concrete
single-implementation method only when the TypedDict is a named module-level
type that documents every key and its default (interface methods take one
frozen dataclass instead). For every such parameter in the production code of
the Python projects, the TypedDict and its TypedDict bases must be module-level
classes of the project, every key must carry a ``#:`` comment, and the comment
of an optional key (``NotRequired``, or a ``total=False`` key not marked
``Required``) must name its default after the word "absent" (``#: ...;
absent: None.``). A third-party options type (an override of a library method
must keep the library's signature) is listed in ``THIRD_PARTY`` with a reason;
a stale entry fails. No method of an interface takes such options: a
``Protocol`` or ``ABC`` class, or a project class that a module-level union of
project classes names (interchangeable implementations such as
``HarnessFacade``).
"""

from __future__ import annotations

import ast
from collections.abc import Iterator, Mapping
from dataclasses import dataclass

#: Production source roots and the import prefix of their modules.
ROOTS: Mapping[str, str] = {
    "backend/apps/": "apps.",
    "backend/common/": "common.",
    "backend/config/": "config.",
    "runner/src/": "src.",
    "push-proxy/push_proxy/": "push_proxy.",
}
_NOT_PRODUCTION = ("/migrations/",)


@dataclass(frozen=True)
class ThirdParty:
    """An options type defined outside the project, and why it is used."""

    path: str
    name: str
    reason: str


THIRD_PARTY: tuple[ThirdParty, ...] = (
    ThirdParty(
        "runner/src/interfaces/websocket/connection.py",
        "socketio.ConnectOptions",
        "overrides python-socketio's AsyncClient.connect, whose keyword options "
        "the local stub types",
    ),
)


@dataclass(frozen=True)
class _Module:
    path: str
    tree: ast.Module
    lines: list[str]


def _module_name(path: str) -> str | None:
    """Return the import name of a production module path, None outside."""
    for root, prefix in ROOTS.items():
        if path.startswith(root) and path.endswith(".py"):
            if any(part in path for part in _NOT_PRODUCTION):
                return None
            dotted = path[len(root) : -len(".py")].replace("/", ".")
            name = prefix + dotted
            return name.removesuffix(".__init__")
    return None


def _modules(texts: Mapping[str, str | None]) -> dict[str, _Module]:
    """Parse every production module, keyed by its import name."""
    modules: dict[str, _Module] = {}
    for path, text in texts.items():
        name = _module_name(path)
        if name is None or text is None:
            continue
        try:
            tree = ast.parse(text, filename=path)
        except SyntaxError:
            continue
        modules[name] = _Module(path, tree, text.splitlines())
    return modules


def _classes(module: _Module) -> dict[str, ast.ClassDef]:
    return {
        node.name: node for node in module.tree.body if isinstance(node, ast.ClassDef)
    }


def _absolute(module_name: str, path: str, node: ast.ImportFrom) -> str | None:
    """Return the absolute module an import statement names."""
    if node.level == 0:
        return node.module
    package = module_name.split(".")
    if not path.endswith("/__init__.py"):
        package = package[:-1]
    if node.level > 1:
        package = package[: -(node.level - 1)]
    return ".".join([*package, *([node.module] if node.module else [])])


def _imported(module_name: str, module: _Module, name: str) -> str | None:
    """Return the module a top-level ``from ... import name`` takes *name* from."""
    for node in ast.walk(module.tree):
        if isinstance(node, ast.ImportFrom) and any(
            (alias.asname or alias.name) == name for alias in node.names
        ):
            return _absolute(module_name, module.path, node)
    return None


def _resolve(
    modules: Mapping[str, _Module], module: _Module, name: str
) -> tuple[_Module, ast.ClassDef] | None:
    """Find class *name* in *module* or in the project module it imports it from."""
    found = _classes(module).get(name)
    if found is not None:
        return module, found
    module_name = _module_name(module.path) or ""
    source = _imported(module_name, module, name)
    if source is None or source not in modules:
        return None
    target = modules[source]
    found = _classes(target).get(name)
    return (target, found) if found is not None else None


def _total(node: ast.ClassDef) -> bool:
    return not any(
        keyword.arg == "total"
        and isinstance(keyword.value, ast.Constant)
        and keyword.value.value is False
        for keyword in node.keywords
    )


def _doc(lines: list[str], lineno: int) -> str:
    """Return the ``#:`` comment block right above line *lineno* (1-based)."""
    block: list[str] = []
    index = lineno - 2
    while index >= 0 and lines[index].strip().startswith("#:"):
        block.insert(0, lines[index].strip()[2:].strip())
        index -= 1
    return " ".join(block)


def _key_problems(module: _Module, node: ast.ClassDef) -> Iterator[str]:
    total = _total(node)
    for statement in node.body:
        if not (
            isinstance(statement, ast.AnnAssign)
            and isinstance(statement.target, ast.Name)
        ):
            continue
        annotation = ast.unparse(statement.annotation)
        optional = "NotRequired[" in annotation or (
            not total and not annotation.startswith("Required[")
        )
        where = f"{module.path}:{statement.lineno} {node.name}.{statement.target.id}"
        doc = _doc(module.lines, statement.lineno)
        if not doc:
            yield f"{where}: document the key in a #: comment"
        elif optional and "absent" not in doc.lower():
            yield f"{where}: name the default of the optional key (absent: ...)"


def _typeddict_problems(
    modules: Mapping[str, _Module],
    module: _Module,
    node: ast.ClassDef,
    seen: set[str],
) -> Iterator[str]:
    if f"{module.path}:{node.name}" in seen:
        return
    seen.add(f"{module.path}:{node.name}")
    yield from _key_problems(module, node)
    for base in node.bases:
        name = ast.unparse(base)
        if name in {"TypedDict", "typing.TypedDict"}:
            continue
        resolved = _resolve(modules, module, name)
        if resolved is None:
            yield f"{module.path}: {node.name} extends {name}, not found"
            continue
        yield from _typeddict_problems(modules, *resolved, seen)


_INTERFACE_BASES = frozenset({"Protocol", "ABC"})


def _union_members(value: ast.expr | None) -> set[str]:
    """Return the names a ``A | B | C`` expression joins, else nothing."""
    if isinstance(value, ast.BinOp) and isinstance(value.op, ast.BitOr):
        left, right = _union_members(value.left), _union_members(value.right)
        return left | right if left and right else set()
    return {value.id} if isinstance(value, ast.Name) else set()


def _is_interface_class(node: ast.ClassDef) -> bool:
    bases = {ast.unparse(base).split("[")[0].split(".")[-1] for base in node.bases}
    meta = any(
        keyword.arg == "metaclass"
        and ast.unparse(keyword.value).split(".")[-1] == "ABCMeta"
        for keyword in node.keywords
    )
    return bool(bases & _INTERFACE_BASES) or meta


def _methods(node: ast.ClassDef) -> set[str]:
    return {
        item.name
        for item in node.body
        if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef)
        and not (item.name.startswith("__") and item.name.endswith("__"))
    }


def interfaces(modules: Mapping[str, _Module]) -> dict[str, set[str]]:
    """Return the interface methods of the project's classes, by class name.

    Every method of a Protocol or an ABC, and the methods that all members of
    a module-level union of two or more project classes share; dunder methods
    (construction) are no interface methods.
    """
    classes = {
        name: node
        for module in modules.values()
        for name, node in _classes(module).items()
    }
    found: dict[str, set[str]] = {}
    for module in modules.values():
        for node in ast.walk(module.tree):
            if isinstance(node, ast.ClassDef) and _is_interface_class(node):
                found.setdefault(node.name, set()).update(_methods(node))
        for statement in module.tree.body:
            if isinstance(statement, ast.Assign | ast.AnnAssign):
                members = _union_members(statement.value)
                if len(members) > 1 and members <= classes.keys():
                    first, *rest = (_methods(classes[m]) for m in members)
                    shared = first.intersection(*rest)
                    for member in members:
                        found.setdefault(member, set()).update(shared)
    return found


def _interface_problems(
    module: _Module, methods: Mapping[str, set[str]]
) -> Iterator[str]:
    """Yield every interface method of *module* that takes Unpack options."""
    for node in ast.walk(module.tree):
        if not isinstance(node, ast.ClassDef) or node.name not in methods:
            continue
        for method in node.body:
            if (
                isinstance(method, ast.FunctionDef | ast.AsyncFunctionDef)
                and method.name in methods[node.name]
                and any(True for _ in _unpacked_in(method))
            ):
                yield (
                    f"{module.path}:{method.lineno}: {node.name}.{method.name} is an "
                    "interface method; it takes one frozen dataclass, not "
                    "**options: Unpack[...] (SPEC 2)"
                )


def _unpacked_in(node: ast.FunctionDef | ast.AsyncFunctionDef) -> Iterator[str]:
    """Yield the type name of the function's ``**kwargs: Unpack[T]``, if any."""
    kwarg = node.args.kwarg
    annotation = kwarg.annotation if kwarg is not None else None
    if (
        isinstance(annotation, ast.Subscript)
        and ast.unparse(annotation.value).split(".")[-1] == "Unpack"
    ):
        yield ast.unparse(annotation.slice)


def _unpacked(module: _Module) -> Iterator[tuple[int, str]]:
    """Yield line and type name of every ``**kwargs: Unpack[T]`` parameter."""
    for node in ast.walk(module.tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            yield from ((node.lineno, name) for name in _unpacked_in(node))


def option_problems(
    texts: Mapping[str, str | None],
    third_party: tuple[ThirdParty, ...] = THIRD_PARTY,
) -> list[str]:
    """Return every undocumented key and every unresolved or stale options type."""
    modules = _modules(texts)
    allowed = {(entry.path, entry.name) for entry in third_party}
    used: set[tuple[str, str]] = set()
    problems: list[str] = []
    seen: set[str] = set()
    interface_names = interfaces(modules)
    for module in sorted(modules.values(), key=lambda item: item.path):
        problems.extend(_interface_problems(module, interface_names))
        for line, name in _unpacked(module):
            if (module.path, name) in allowed:
                used.add((module.path, name))
                continue
            resolved = _resolve(modules, module, name)
            if resolved is None:
                problems.append(
                    f"{module.path}:{line}: Unpack[{name}] is no module-level "
                    "TypedDict of the project"
                )
                continue
            problems.extend(_typeddict_problems(modules, *resolved, seen))
    for entry in third_party:
        if (entry.path, entry.name) not in used:
            problems.append(f"THIRD_PARTY entry {entry.path} {entry.name} is unused")
        if not entry.reason.strip():
            problems.append(
                f"THIRD_PARTY entry {entry.path} {entry.name} has no reason"
            )
    return problems
