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
3. Temporary directories: mutmut runs the tests of several mutants at once, and
   every pytest session keeps its numbered basetemp in one shared root
   (``/tmp/pytest-of-<user>``) and removes the stale ones of the others when it
   ends. Two sessions cleaning at once race (one locks a directory the other is
   removing), pytest warns "(rm_rf) error removing ...", ``filterwarnings =
   error`` raises it and leaves the directory scan unclosed, and mutmut reports
   the exception escaping ``pytest.main`` as a "suspicious" mutant (exit 35)
   whatever its tests did. Here every session gets a basetemp of its own below
   one folder of the launcher process (mutmut's fork and forkserver children
   inherit it), removed when the session ends; the folder goes when the
   launcher exits.

Each replaced mutmut function must exist, so a mutmut that renames one fails
here instead of running unchanged. The project's tests (and the processes they
start) do not see ``scripts/`` on their path.
"""

from __future__ import annotations

import atexit
import itertools
import os
import shutil
import sys
import tempfile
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
from mutmut.runners.harness import PytestRunner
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
_execute_pytest = PytestRunner.execute_pytest

#: The environment variable that names the folder of the sessions' basetemps.
BASETEMP_ROOT = "REPO_RULES_MUTMUT_BASETEMP"
_sessions = itertools.count()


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


def execute_pytest(runner: PytestRunner, params: list[str], **kwargs: object) -> int:
    """Run one pytest session of mutmut with a basetemp of its own, then remove it."""
    basetemp = Path(os.environ[BASETEMP_ROOT]) / f"{os.getpid()}-{next(_sessions)}"
    try:
        return _execute_pytest(runner, [*params, f"--basetemp={basetemp}"], **kwargs)
    finally:
        shutil.rmtree(basetemp, ignore_errors=True)


def _remove_basetemp_root(root: str, owner: int) -> None:
    """Remove the basetemp folder in the process that made it (children inherit atexit)."""
    if os.getpid() == owner:
        shutil.rmtree(root, ignore_errors=True)


def without_scripts(entries: Iterable[str]) -> list[str]:
    """Return path *entries* without ``scripts/`` (empty entries stay)."""
    return [entry for entry in entries if not entry or Path(entry).resolve() != SCRIPTS]


def install() -> None:
    """Replace the mutmut functions named in the module docstring."""
    sys.path[:] = without_scripts(sys.path)
    pythonpath = without_scripts(os.environ.get("PYTHONPATH", "").split(os.pathsep))
    os.environ["PYTHONPATH"] = os.pathsep.join(pythonpath)
    if BASETEMP_ROOT not in os.environ:
        root = tempfile.mkdtemp(prefix="mutmut-basetemp-")
        os.environ[BASETEMP_ROOT] = root
        atexit.register(_remove_basetemp_root, root, os.getpid())
    patches: tuple[tuple[tuple[ModuleType | type, ...], str, object], ...] = (
        ((MutationVisitor,), "_skip_node_and_children", skip_node_and_children),
        (
            (file_mutation,),
            "function_trampoline_arrangement",
            function_trampoline_arrangement,
        ),
        ((format_utils, mutmut_cli, file_mutation), "get_mutant_name", mutant_name),
        ((stats, trampoline), "record_trampoline_hit", record_trampoline_hit),
        ((PytestRunner,), "execute_pytest", execute_pytest),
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
