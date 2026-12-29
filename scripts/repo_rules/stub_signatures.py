"""Local type stubs (``<project>/typings``) match the libraries they stand in for.

Pyright trusts a stub over the library, so a stub that declares a function,
class or method the library lacks, names a parameter it does not take, makes
a required parameter optional or leaves a required one out hides a real
error. Each project's tests check their stubs against the installed library
(``tests/project/test_typings.py``): every public module-level function,
class, constant and method a stub declares must exist, and every parameter of
a stub function must be one of the library function's, in the same position
and kind (a positional-only stub parameter may have any name), with a
default only where the library has one; the stub may leave out optional
parameters (a minimal stub declares what the project calls).
Private stub names (``_Client``) type values the library creates under other
or dynamic names, and TypedDict or Protocol classes are typing constructs:
neither is looked up. ``**options: Unpack[Options]`` stands for the keyword
parameters of the stub's TypedDict ``Options``. Library callables whose
signature Python cannot read (C functions) are checked for existence only.
"""

from __future__ import annotations

import ast
import importlib
import inspect
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_TYPING_CONSTRUCTS = frozenset({"TypedDict", "Protocol"})
#: TypedDict classes of a stub: their keys, each with whether it may be left out.
TypedDicts = dict[str, dict[str, bool]]


@dataclass(frozen=True)
class Parameters:
    """The parameters of a stub or library function, by kind."""

    positional: tuple[tuple[str, bool], ...]
    keyword: dict[str, bool]
    star_args: bool
    star_kwargs: bool
    #: Leading positional parameters callers cannot name (``/``).
    positional_only: int = 0


def stub_modules(typings: Path) -> dict[str, Path]:
    """Return the module name of every stub file below *typings*."""
    modules: dict[str, Path] = {}
    for path in sorted(typings.rglob("*.pyi")):
        parts = list(path.relative_to(typings).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        modules[".".join(parts)] = path
    return modules


def _base_name(node: ast.expr) -> str:
    if isinstance(node, ast.Subscript):
        return _base_name(node.value)
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def typed_dicts(tree: ast.Module) -> TypedDicts:
    """Return the TypedDict classes of a stub with their keys."""
    found: TypedDicts = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and any(
            _base_name(base) == "TypedDict" for base in node.bases
        ):
            total = not any(
                k.arg == "total"
                and isinstance(k.value, ast.Constant)
                and k.value.value is False
                for k in node.keywords
            )
            found[node.name] = {
                item.target.id: not total
                for item in node.body
                if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name)
            }
    return found


def _unpacked(arguments: ast.arguments, options: TypedDicts) -> dict[str, bool] | None:
    """Return the keys of ``**kwargs: Unpack[TypedDict]``, None for other kwargs."""
    annotation = arguments.kwarg.annotation if arguments.kwarg else None
    if (
        isinstance(annotation, ast.Subscript)
        and _base_name(annotation.value) == "Unpack"
        and isinstance(annotation.slice, ast.Name)
    ):
        return options.get(annotation.slice.id)
    return None


def _stub_parameters(
    node: ast.FunctionDef | ast.AsyncFunctionDef, options: TypedDicts
) -> Parameters:
    arguments = node.args
    ordered = [*arguments.posonlyargs, *arguments.args]
    defaults = [False] * (len(ordered) - len(arguments.defaults)) + [True] * len(
        arguments.defaults
    )
    keyword = {
        a.arg: d is not None
        for a, d in zip(arguments.kwonlyargs, arguments.kw_defaults, strict=True)
    }
    unpacked = _unpacked(arguments, options)
    return Parameters(
        tuple((a.arg, d) for a, d in zip(ordered, defaults, strict=True)),
        keyword | (unpacked or {}),
        arguments.vararg is not None,
        arguments.kwarg is not None and unpacked is None,
        len(arguments.posonlyargs),
    )


def _library_parameters(signature: inspect.Signature) -> Parameters:
    kinds = inspect.Parameter
    values = list(signature.parameters.values())
    return Parameters(
        tuple(
            (p.name, p.default is not kinds.empty)
            for p in values
            if p.kind in {kinds.POSITIONAL_ONLY, kinds.POSITIONAL_OR_KEYWORD}
        ),
        {
            p.name: p.default is not kinds.empty
            for p in values
            if p.kind in {kinds.POSITIONAL_OR_KEYWORD, kinds.KEYWORD_ONLY}
        },
        any(p.kind is kinds.VAR_POSITIONAL for p in values),
        any(p.kind is kinds.VAR_KEYWORD for p in values),
    )


def _positional_problems(
    stub: Parameters, library: Parameters, *, method: bool
) -> Iterator[str]:
    for index, (name, default) in enumerate(stub.positional):
        if index >= len(library.positional):
            if not library.star_args:
                yield f"takes no positional parameter {name!r}"
            continue
        known, known_default = library.positional[index]
        named = index >= stub.positional_only and not (method and index == 0)
        if known != name and named:
            yield f"parameter {index + 1} is {known!r}, the stub says {name!r}"
        elif default and not known_default:
            yield f"parameter {name!r} is required"
    for name, default in library.positional[len(stub.positional) :]:
        if not default and name not in stub.keyword:
            yield f"leaves out the required parameter {name!r}"


def _keyword_problems(stub: Parameters, library: Parameters) -> Iterator[str]:
    for name, default in stub.keyword.items():
        if name not in library.keyword:
            if not library.star_kwargs:
                yield f"takes no keyword parameter {name!r}"
        elif default and not library.keyword[name]:
            yield f"parameter {name!r} is required"
    positional = {name for name, _ in library.positional}
    for name, default in library.keyword.items():
        if name not in positional and not default and name not in stub.keyword:
            yield f"leaves out the required keyword parameter {name!r}"
    if stub.star_args and not library.star_args:
        yield "takes no *args"
    if stub.star_kwargs and not library.star_kwargs:
        yield "takes no **kwargs"


def signature_problems(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    library: object,
    *,
    method: bool,
    options: TypedDicts | None = None,
) -> list[str]:
    """Compare a stub function with the library callable it declares."""
    function: object = getattr(library, "__func__", library)
    target = function if isinstance(library, (staticmethod, classmethod)) else library
    if isinstance(target, property) or not callable(target):
        return []
    try:
        signature = inspect.signature(target)
    except (TypeError, ValueError):
        return []
    stub = _stub_parameters(node, options or {})
    found = _library_parameters(signature)
    return [
        *_positional_problems(stub, found, method=method),
        *_keyword_problems(stub, found),
    ]


def _public(name: str) -> bool:
    return not name.startswith("_") or (name.startswith("__") and name.endswith("__"))


def _declared(node: ast.stmt) -> Iterator[tuple[str, ast.stmt]]:
    if isinstance(node, (*_FUNCTIONS, ast.ClassDef)):
        yield node.name, node
    elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        yield node.target.id, node
    elif isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Name):
                yield target.id, node


def _overloaded(node: ast.stmt) -> bool:
    return isinstance(node, _FUNCTIONS) and any(
        isinstance(d, ast.Name) and d.id == "overload" for d in node.decorator_list
    )


def _typing_construct(node: ast.stmt) -> bool:
    return isinstance(node, ast.ClassDef) and any(
        _base_name(base) in _TYPING_CONSTRUCTS for base in node.bases
    )


def _class_problems(
    where: str, node: ast.ClassDef, library: object, options: TypedDicts
) -> Iterator[str]:
    if not inspect.isclass(library):
        yield f"{where} is not a class in the library"
        return
    for item in node.body:
        if not isinstance(item, _FUNCTIONS) or not _public(item.name):
            continue
        try:
            member = inspect.getattr_static(library, item.name)
        except AttributeError:
            yield f"{where}.{item.name} does not exist in the library"
            continue
        if not _overloaded(item):
            yield from (
                f"{where}.{item.name}: {problem}"
                for problem in signature_problems(
                    item, member, method=True, options=options
                )
            )


def module_problems(name: str, source: str, module: ModuleType) -> list[str]:
    """Compare one stub module (its source) with the imported library module."""
    problems: list[str] = []
    tree = ast.parse(source)
    options = typed_dicts(tree)
    for node in tree.body:
        for declared, statement in _declared(node):
            if not _public(declared) or _typing_construct(statement):
                continue
            where = f"{name}.{declared}"
            if not hasattr(module, declared):
                problems.append(f"{where} does not exist in the library")
            elif isinstance(statement, ast.ClassDef):
                problems.extend(
                    _class_problems(
                        where, statement, getattr(module, declared), options
                    )
                )
            elif isinstance(statement, _FUNCTIONS) and not _overloaded(statement):
                problems.extend(
                    f"{where}: {problem}"
                    for problem in signature_problems(
                        statement,
                        getattr(module, declared),
                        method=False,
                        options=options,
                    )
                )
    return problems


def problems(
    typings: Path, importer: Callable[[str], ModuleType] = importlib.import_module
) -> list[str]:
    """Check every stub module below *typings* against the installed library."""
    found: list[str] = []
    for name, path in stub_modules(typings).items():
        try:
            module = importer(name)
        except ImportError as error:
            found.append(f"{name}: the library is not importable ({error})")
            continue
        found.extend(module_problems(name, path.read_text(encoding="utf-8"), module))
    return found
