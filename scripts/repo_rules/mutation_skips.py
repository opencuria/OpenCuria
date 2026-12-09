"""Code that mutmut never mutates in the modules a project mutates.

A 100% mutation score says nothing about a function mutmut never mutated.
mutmut 3.10 (``mutmut/mutation/file_mutation.py``) leaves out, without a word:

- functions with a decorator, unless it is a single ``@staticmethod`` or
  ``@classmethod``. ``repo_rules.mutmut_launcher``, which runs mutmut for every
  project, also mutates functions whose decorators all appear in
  ``TRANSPARENT_DECORATORS``;
- methods of ``Protocol`` classes;
- functions named ``__getattribute__``, ``__setattr__`` or ``__new__``, and
  ``__init__`` / ``_generate_next_value_`` of enums;
- code that is not in a function at the top level of the module or a method of
  a class there (e.g. methods of a nested class, functions below an ``if``);
- code marked ``# pragma: no mutate``.

``problems`` reads every module of a run (mutmut writes a ``.meta`` file for
each module ``only_mutate`` selects) and reports every such function with
logic (more than a docstring, ``pass`` or ``...``), every ``no mutate``
pragma, and every decorated top-level function only the launcher mutates
that has mutable code but no mutant in the run (mutmut ran without the
launcher). There is no allowlist: move logic mutmut cannot reach into a
function it mutates.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

#: Decorators that wrap a function without changing what calling it runs, so
#: the launcher can keep them on mutmut's trampoline and drop them from the
#: original and mutated copies the trampoline calls.
TRANSPARENT_DECORATORS = frozenset({
    "override",
    "typing.override",
    "typing_extensions.override",
    "property",
    "cache",
    "functools.cache",
    "contextmanager",
    "contextlib.contextmanager",
    "asynccontextmanager",
    "contextlib.asynccontextmanager",
})  # fmt: skip
#: Decorators mutmut itself accepts, each only alone.
SINGLE_DECORATORS = frozenset({"staticmethod", "classmethod"})
NEVER_MUTATED_NAMES = frozenset({"__getattribute__", "__setattr__", "__new__"})
ENUM_HOOK_NAMES = frozenset({"__init__", "_generate_next_value_"})
ENUM_BASES = frozenset({"Enum", "IntEnum", "StrEnum", "Flag", "IntFlag"})
PROTOCOL_BASES = frozenset({
    "Protocol", "typing.Protocol", "typing_extensions.Protocol"
})  # fmt: skip
PRAGMA = "pragma: no mutate"
CLASS_SEPARATOR = "ǁ"
#: Node types of which mutmut mutates every occurrence outside annotations.
_ALWAYS_MUTATED = (ast.Compare, ast.BoolOp, ast.BinOp, ast.AugAssign, ast.IfExp)
_ANNOTATION_FIELDS = frozenset({"annotation", "returns"})
#: Calls mutmut never mutates, arguments included.
NEVER_MUTATED_CALLS = frozenset({"len", "isinstance"})


@dataclass(frozen=True)
class Function:
    """A function of a mutated module and what mutmut does with it."""

    qualname: str
    line: int
    #: Why mutmut never mutates it; empty when it does.
    skipped: str
    has_logic: bool
    #: mutmut's name of its mutants (``x_f``, ``xǁCǁf``); empty when nested.
    mangled: str = ""
    #: Whether only the launcher makes mutmut mutate it.
    launcher_only: bool = False
    #: Whether mutmut certainly creates a mutant of it when it mutates it.
    mutable: bool = False


def dotted_name(node: ast.expr) -> str:
    """Return ``a.b.c`` for a name or attribute chain, else an empty string."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        owner = dotted_name(node.value)
        return f"{owner}.{node.attr}" if owner else ""
    return ""


def _base_names(node: ast.ClassDef) -> list[str]:
    names: list[str] = []
    for base in node.bases:
        value = base.value if isinstance(base, ast.Subscript) else base
        names.append(dotted_name(value))
    return names


def _is_enum(node: ast.ClassDef) -> bool:
    return any(name.rpartition(".")[2] in ENUM_BASES for name in _base_names(node))


def _is_protocol(node: ast.ClassDef) -> bool:
    return any(name in PROTOCOL_BASES for name in _base_names(node))


def _code(body: Sequence[ast.stmt]) -> list[ast.stmt]:
    """Return *body* without its docstring, ``pass`` and ``...`` statements."""
    return [
        statement
        for index, statement in enumerate(body)
        if not isinstance(statement, ast.Pass)
        and not (
            isinstance(statement, ast.Expr)
            and isinstance(statement.value, ast.Constant)
            and (
                statement.value.value is Ellipsis
                or (index == 0 and isinstance(statement.value.value, str))
            )
        )
    ]


def _nodes(node: ast.AST) -> Iterator[ast.AST]:
    """Yield *node* and what mutmut mutates below it (no annotations)."""
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in NEVER_MUTATED_CALLS
    ):
        return
    yield node
    for field, value in ast.iter_fields(node):
        if field in _ANNOTATION_FIELDS:
            continue
        children = cast("list[object]", value) if isinstance(value, list) else [value]
        for child in children:
            if isinstance(child, ast.AST):
                yield from _nodes(child)


def _always_mutated(node: ast.AST) -> bool:
    if isinstance(node, _ALWAYS_MUTATED):
        return True
    if isinstance(node, ast.Call):
        return bool(node.args or node.keywords)
    return isinstance(node, ast.Constant) and isinstance(node.value, (str, int, float))


def _mutable(function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Whether mutmut certainly creates a mutant of *function*'s body."""
    return any(
        _always_mutated(node)
        for statement in _code(function.body)
        for node in _nodes(statement)
    )


def _shown(decorator: ast.expr) -> str:
    """Return how a problem names *decorator*: ``@name`` or ``@name(...)``."""
    if isinstance(decorator, ast.Call):
        return f"@{dotted_name(decorator.func) or '<expression>'}(...)"
    return f"@{dotted_name(decorator) or '<expression>'}"


def _decorator_problem(decorators: list[ast.expr]) -> str:
    names = [dotted_name(item) for item in decorators]
    if not names or all(name in TRANSPARENT_DECORATORS for name in names):
        return ""
    if len(names) == 1 and names[0] in SINGLE_DECORATORS:
        return ""
    return f"decorated with {', '.join(map(_shown, decorators))}"


def _skip_reason(
    function: ast.FunctionDef | ast.AsyncFunctionDef, owner: ast.ClassDef | None
) -> str:
    if owner is not None and _is_protocol(owner):
        return "a method of a Protocol class"
    if function.name in NEVER_MUTATED_NAMES or (
        owner is not None and _is_enum(owner) and function.name in ENUM_HOOK_NAMES
    ):
        return f"named {function.name}"
    return _decorator_problem(function.decorator_list)


def _function(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    qualname: str,
    owner: ast.ClassDef | None,
    mangled: str = "",
) -> Function:
    names = [dotted_name(item) for item in function.decorator_list]
    skipped = _skip_reason(function, owner)
    return Function(
        qualname=qualname,
        line=function.lineno,
        skipped=skipped,
        has_logic=bool(_code(function.body)),
        mangled=mangled,
        launcher_only=not skipped
        and bool(names)
        and not (len(names) == 1 and names[0] in SINGLE_DECORATORS),
        mutable=_mutable(function),
    )


def _unreached(node: ast.AST, prefix: str, reason: str) -> Iterator[Function]:
    """Yield every function below *node*, none of which mutmut reaches."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield Function(
                f"{prefix}{child.name}",
                child.lineno,
                reason,
                has_logic=bool(_code(child.body)),
            )
        elif isinstance(child, ast.ClassDef):
            yield from _unreached(child, f"{prefix}{child.name}.", reason)
        else:
            yield from _unreached(child, prefix, reason)


def _inner(
    node: ast.AST, prefix: str, owner: ast.ClassDef | None = None
) -> Iterator[Function]:
    """Yield the functions nested in a mutated function, mutated with it."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            nested = _function(child, f"{prefix}{child.name}", owner)
            yield nested
            if not nested.skipped:
                yield from _inner(child, f"{nested.qualname}.")
        elif isinstance(child, ast.ClassDef):
            if _is_protocol(child):
                reason = "a method of a Protocol class"
                yield from _unreached(child, f"{prefix}{child.name}.", reason)
            else:
                yield from _inner(child, f"{prefix}{child.name}.", child)
        else:
            yield from _inner(child, prefix, owner)


def _top_level(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    qualname: str,
    owner: ast.ClassDef | None,
    mangled: str,
) -> Iterator[Function]:
    found = _function(function, qualname, owner, mangled)
    yield found
    if not found.skipped:
        yield from _inner(function, f"{qualname}.")


def _class(node: ast.ClassDef) -> Iterator[Function]:
    nested_reason = "not a method of a class at the top level of the module"
    for child in node.body:
        qualname = f"{node.name}.{getattr(child, 'name', '')}"
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            mangled = f"x{CLASS_SEPARATOR}{node.name}{CLASS_SEPARATOR}{child.name}"
            yield from _top_level(child, qualname, node, mangled)
        elif isinstance(child, ast.ClassDef):
            yield from _unreached(child, f"{qualname}.", nested_reason)
        else:
            yield from _unreached(child, f"{node.name}.", nested_reason)


def functions(tree: ast.Module) -> Iterator[Function]:
    """Yield every function of a module with what mutmut does with it."""
    for statement in tree.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            name = statement.name
            yield from _top_level(statement, name, None, f"x_{name}")
        elif isinstance(statement, ast.ClassDef):
            yield from _class(statement)
        else:
            reason = "not at the top level of the module or of a class there"
            yield from _unreached(statement, "", reason)


def _mutant_functions(codes: Mapping[str, object]) -> set[str]:
    return {key.rpartition(".")[2].partition("__mutmut_")[0] for key in codes}


def module_problems(
    module: str, source: str, codes: Mapping[str, object] | None
) -> list[str]:
    """Return what *module*'s mutants leave out; *codes*: its mutants in the run."""
    found = [
        f"{module}:{number}: '# {PRAGMA}' hides code from mutation testing, "
        "document equivalent mutants instead"
        for number, line in enumerate(source.splitlines(), start=1)
        if PRAGMA in line
    ]
    mutated = _mutant_functions(codes or {})
    for function in functions(ast.parse(source)):
        where = f"{module}:{function.line} {function.qualname}"
        if function.skipped and function.has_logic:
            found.append(f"{where}: mutmut never mutates it ({function.skipped})")
        elif (
            function.launcher_only
            and function.mutable
            and function.mangled
            and function.mangled not in mutated
        ):
            found.append(
                f"{where}: decorated, and the run has no mutant of it: "
                "run mutmut through repo_rules.mutmut_launcher"
            )
    return found


def problems(directory: Path, codes: Mapping[str, Mapping[str, object]]) -> list[str]:
    """Return the problems of every module of a run of the project *directory*.

    *codes* maps each module mutmut mutated (its path below the project) to
    the exit codes of its mutants.
    """
    found: list[str] = []
    for module, module_codes in sorted(codes.items()):
        path = directory / module
        if not path.is_file():
            found.append(f"{module}: mutated in the run but not in the project")
            continue
        source = path.read_text(encoding="utf-8")
        found.extend(module_problems(module, source, module_codes))
    return found
