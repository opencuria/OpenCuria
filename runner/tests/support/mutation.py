"""Run mutmut on the runner, whose top-level package is named ``src``.

mutmut 3 expects the src layout, where ``src/`` only holds the packages: it
drops a leading ``src.`` from the module names it derives from file paths, and
its stats run refuses every function of a module whose name starts with
``src.``. The runner's package *is* ``src`` (tests import ``src.runtime...``),
so here the names keep the prefix and the refusal lets them through; mutmut
works unchanged otherwise. Checked against the pinned mutmut 3.10.0.

Usage, from ``runner/``: ``python -m tests.support.mutation run`` (any mutmut
command and option, e.g. ``results`` or ``show <mutant>``).
"""

from __future__ import annotations

from pathlib import Path
from types import ModuleType
from typing import SupportsIndex

import mutmut.__main__ as mutmut_cli
from mutmut import stats
from mutmut.mutation import file_mutation, trampoline
from mutmut.utils import format_utils
from typing_extensions import override

#: The runner's top-level package, which mutmut takes for a source folder.
PACKAGE_PREFIX = "src."

_record_trampoline_hit = stats.record_trampoline_hit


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


def install() -> None:
    """Make every mutmut module that names mutants use the runner's module names."""
    patches: tuple[tuple[tuple[ModuleType, ...], str, object], ...] = (
        ((format_utils, mutmut_cli, file_mutation), "get_mutant_name", mutant_name),
        ((stats, trampoline), "record_trampoline_hit", record_trampoline_hit),
    )
    for modules, name, replacement in patches:
        for module in modules:
            if not hasattr(module, name):
                message = f"{module.__name__} has no {name}: check this launcher"
                raise RuntimeError(message)
            setattr(module, name, replacement)


if __name__ == "__main__":
    install()
    mutmut_cli.cli()
