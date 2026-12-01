"""Import boundaries: one-way layering and transport-free components."""

from __future__ import annotations

import ast
from graphlib import CycleError, TopologicalSorter
from importlib.util import resolve_name
from pathlib import Path

import pytest

RUNNER_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = RUNNER_ROOT / "src"


def _module_name(path: Path) -> str:
    parts = path.relative_to(RUNNER_ROOT).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _imports(path: Path) -> set[str]:
    """Resolve every import, including function-local and TYPE_CHECKING ones."""
    module = _module_name(path)
    anchor = module if path.name == "__init__.py" else module.rpartition(".")[0]
    imported: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), anchor)
            imported.add(base)
            imported.update(f"{base}.{alias.name}" for alias in node.names)
    return imported


def test_runner_modules_are_acyclic() -> None:
    """Move shared pieces into a lower module instead of importing lazily."""
    paths = {_module_name(path): path for path in SOURCE_ROOT.rglob("*.py")}
    graph = {
        module: (_imports(path) & paths.keys()) - {module}
        for module, path in paths.items()
    }
    try:
        tuple(TopologicalSorter(graph).static_order())
    except CycleError as error:
        pytest.fail("Runner import cycle: " + " -> ".join(reversed(error.args[1])))


@pytest.mark.parametrize(
    ("relative", "forbidden", "allowed_src"),
    [
        # Transfer framing owns protocol state only; events arrive injected.
        ("interfaces/file_transfers.py", {"aiohttp", "socketio"}, set()),
        # Desktop forwarding gets lookups and admission through narrow ports.
        (
            "interfaces/desktop_proxy.py",
            {"socketio"},
            {"src.models", "src.services.capture_fence"},
        ),
        # The resource collector receives VM observations from its caller.
        ("services/system_metrics.py", {"aiohttp", "socketio"}, {"src.config"}),
    ],
)
def test_components_stay_independent_of_transport_and_orchestration(
    relative: str, forbidden: set[str], allowed_src: set[str]
) -> None:
    violations = {
        module
        for module in _imports(SOURCE_ROOT / relative)
        if module.split(".")[0] in forbidden
        or (
            module.startswith("src.")
            and not any(module == a or module.startswith(a + ".") for a in allowed_src)
        )
    }
    assert not violations, f"{relative}: {sorted(violations)}"


def test_only_the_metrics_collector_probes_the_host() -> None:
    """Adapters schedule sampling; runtimes leave capacity admission to the backend."""
    violations = [
        str(path.relative_to(SOURCE_ROOT))
        for package in ("interfaces", "runtime")
        for path in (SOURCE_ROOT / package).rglob("*.py")
        if any(module.split(".")[0] == "psutil" for module in _imports(path))
    ]
    assert not violations
