"""Run mutmut for a project with two changes, checked against mutmut 3.10.0.

Usage, from a project directory (``backend/``, ``runner/``, ``push-proxy/``)
with the project's interpreter, which has mutmut:
``PYTHONPATH=../scripts python -m repo_rules.mutmut_launcher run`` (any mutmut
command and option, e.g. ``results`` or ``show <mutant>``).

1. Decorated functions: mutmut mutates no function with a decorator except a
   single ``@staticmethod`` or ``@classmethod``, so it would leave out every
   ``@override`` method and every context manager. Here it also mutates the
   functions whose decorators all appear in
   ``repo_rules.mutation_skips.TRANSPARENT_DECORATORS``: the trampoline keeps
   the decorators, the original and mutated copies it calls go without them.
   ``repo_rules.mutation_floors`` fails for a function with logic that mutmut
   still leaves out, and for one only this launcher mutates that has no mutant.
2. Module names: mutmut drops a leading ``src.`` from the module names it
   derives from file paths (the src layout) and its stats run refuses names
   starting with ``src.``. The runner's top-level package *is* ``src`` (tests
   import ``src.runtime...``), so names keep the prefix and the refusal lets
   them through. No other project has a ``src`` package.

Each replaced mutmut function must exist, so a mutmut that renames one fails
here instead of running unchanged. The project's tests (and the processes they
start) do not see ``scripts/`` on their path.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path
from types import ModuleType
from typing import SupportsIndex

import libcst as cst
import mutmut.__main__ as mutmut_cli
from libcst.helpers import get_full_name_for_node
from mutmut import stats
from mutmut.mutation import file_mutation, trampoline
from mutmut.mutation.file_mutation import MODULE_STATEMENT, Mutation, MutationVisitor
from mutmut.utils import format_utils
from typing_extensions import override

from repo_rules.mutation_skips import TRANSPARENT_DECORATORS

SCRIPTS = Path(__file__).resolve().parents[1]
#: The runner's top-level package, which mutmut takes for a source folder.
PACKAGE_PREFIX = "src."

_Arrangement = tuple[
    Sequence[MODULE_STATEMENT],
    Sequence[MODULE_STATEMENT],
    Sequence[MODULE_STATEMENT],
    Sequence[str],
]

# The replaced functions; the method is read from the class dictionary.
_skip_node_and_children = vars(MutationVisitor)["_skip_node_and_children"]
_function_trampoline_arrangement = file_mutation.function_trampoline_arrangement
_record_trampoline_hit = stats.record_trampoline_hit


def is_transparent(decorator: cst.Decorator) -> bool:
    """Whether *decorator* is a plain name the launcher mutates through."""
    expression = decorator.decorator
    if not isinstance(expression, (cst.Name, cst.Attribute)):
        return False
    return get_full_name_for_node(expression) in TRANSPARENT_DECORATORS


def skip_node_and_children(visitor: MutationVisitor, node: cst.CSTNode) -> bool:
    """Skip what mutmut skips, except functions with transparent decorators.

    Enum hooks and functions mutmut skips for a pragma (it records them in
    ``ignored_functions``) stay skipped.
    """
    if not _skip_node_and_children(visitor, node):
        return False
    if (
        not isinstance(node, cst.FunctionDef)
        or not node.decorators
        or not all(map(is_transparent, node.decorators))
        or node.name.value in file_mutation.NEVER_MUTATE_ENUM_FUNCTION_NAMES
        or node.name.value in visitor.ignored_functions
    ):
        return True
    return _skip_node_and_children(visitor, node.with_changes(decorators=()))


def function_trampoline_arrangement(
    function: cst.FunctionDef, mutants: Iterable[Mutation], class_name: str | None
) -> _Arrangement:
    """Arrange like mutmut; transparent decorators stay on the trampoline only."""
    kept = [item for item in function.decorators if not is_transparent(item)]
    if len(kept) == len(function.decorators):
        return _function_trampoline_arrangement(function, mutants, class_name)
    declarations, methods, assignments, names = _function_trampoline_arrangement(
        function.with_changes(decorators=kept), mutants, class_name
    )
    first, *copies = methods
    if not isinstance(first, cst.FunctionDef) or not first.decorators:
        message = "mutmut's first arranged function is no longer the trampoline"
        raise RuntimeError(message)
    wrapped = first.with_changes(
        decorators=[*function.decorators, first.decorators[-1]]
    )
    return declarations, [wrapped, *copies], assignments, names


class _PackageModuleName(str):
    """A ``src.`` module name; mutmut's refusal asks only whether it starts so."""

    __slots__ = ()

    @override
    def startswith(
        self,
        prefix: str | tuple[str, ...],
        start: SupportsIndex | None = None,
        end: SupportsIndex | None = None,
        /,
    ) -> bool:
        if prefix == PACKAGE_PREFIX:
            return False
        return super().startswith(prefix, start, end)


def mutant_name(relative_source_path: Path, mutant_method_name: str) -> str:
    """Return ``<module>.<function>`` with the module named as Python imports it."""
    module = relative_source_path.with_suffix("").as_posix().replace("/", ".")
    return f"{module}.{mutant_method_name}".replace(".__init__.", ".")


def record_trampoline_hit(name: str, caller: str | None = None) -> None:
    """Record a test's call of a mutated function, ``src.`` module names too."""
    _record_trampoline_hit(_PackageModuleName(name), caller=caller)


def without_scripts(entries: Iterable[str]) -> list[str]:
    """Return path *entries* without ``scripts/`` (empty entries stay)."""
    return [entry for entry in entries if not entry or Path(entry).resolve() != SCRIPTS]


def install() -> None:
    """Replace the mutmut functions named in the module docstring."""
    sys.path[:] = without_scripts(sys.path)
    pythonpath = without_scripts(os.environ.get("PYTHONPATH", "").split(os.pathsep))
    os.environ["PYTHONPATH"] = os.pathsep.join(pythonpath)
    patches: tuple[tuple[tuple[ModuleType | type, ...], str, object], ...] = (
        ((MutationVisitor,), "_skip_node_and_children", skip_node_and_children),
        (
            (file_mutation,),
            "function_trampoline_arrangement",
            function_trampoline_arrangement,
        ),
        ((format_utils, mutmut_cli, file_mutation), "get_mutant_name", mutant_name),
        ((stats, trampoline), "record_trampoline_hit", record_trampoline_hit),
    )
    for owners, name, replacement in patches:
        for owner in owners:
            if not hasattr(owner, name):
                message = f"{owner.__name__} has no {name}: check this launcher"
                raise RuntimeError(message)
            setattr(owner, name, replacement)


if __name__ == "__main__":
    install()
    mutmut_cli.cli()
