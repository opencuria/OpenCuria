"""Backend guest programs and Computer Use's driver and desktop test programs run on 3.8.

The runner checks its own guest programs in runner/tests/project/test_guest_python.py
(they need the runner's module values); these need no project import.
"""

import functools
from pathlib import Path

from repo_rules.guest_python import (
    GuestProgram,
    GuestSite,
    UnresolvedProgramError,
    guest_sites,
    site_programs,
)
from repo_rules.python38 import python38_grammar_errors, python38_violations
from repo_rules.repository import REPO_ROOT

BACKEND_ROOTS = tuple(
    REPO_ROOT / "backend" / name for name in ("apps", "common", "config")
)
NATIVE_DRIVER = REPO_ROOT / "packages" / "computer-use" / "native"
#: The programs the desktop tests start, on the test desktop's system Python.
DESKTOP_TEST_PROGRAMS = REPO_ROOT / "packages" / "computer-use" / "test" / "fixtures"
#: What they import besides the guest packages: the test desktop's python3-pyqt5.
DESKTOP_TEST_PACKAGES = frozenset({"PyQt5"})

#: Backend places that hand Python to a guest and resolve from the AST.
_RESOLVED = frozenset(
    {
        "apps/harness/access/safe_files.py::_read_stream",
        "apps/harness/access/skill_trees.py::_run",
        "apps/harness/engines/claude/runtime_state.py::ClaudeRuntimeState._run_managed_script",
        "apps/harness/engines/codex/mcp_bridge.py::ManagedMcpBridge.start",
        "apps/harness/engines/shared/guest_programs.py::run_guest_program",
        "apps/runners/scripts/qemu_desktop_session.sh::<module>",
        "apps/workspace_files/services/guest_scripts.py::stat_command",
    }
)
#: Places that name Python but hand no program to a guest, with the reason.
_NOT_GUEST_PROGRAMS = {
    "apps/harness/access/guest.py::<module>": (
        "the guests' native Python paths; what they run are flagged argument lists "
        "(codex/mcp_bridge.py)"
    ),
    "apps/runners/services/catalog.py::<module>": "apt package list of an image recipe",
    "config/settings/production.py::<module>": (
        "the operator's key generation hint in an error message, run on the host"
    ),
}


@functools.cache
def _backend_sites() -> tuple[tuple[str, GuestSite, Path], ...]:
    return tuple(
        (f"{root.name}/{site.id}", site, root)
        for root in BACKEND_ROOTS
        for site in guest_sites(root)
    )


def _programs(site: GuestSite, root: Path) -> list[GuestProgram] | None:
    try:
        return site_programs(site, root)
    except UnresolvedProgramError:
        return None


def _violations(programs: dict[str, str], workdir: Path, local: frozenset[str]):
    grammar = python38_grammar_errors(programs, workdir)
    found = {
        label: python38_violations(code, local) + grammar.get(label, [])
        for label, code in programs.items()
    }
    return {label: problems for label, problems in found.items() if problems}


def test_every_backend_guest_python_site_is_listed():
    found = {site_id for site_id, _, _ in _backend_sites()}
    listed = _RESOLVED | _NOT_GUEST_PROGRAMS.keys()

    assert found - listed == set(), "new guest Python: check it and list it here"
    assert listed - found == set(), "stale guest Python sites"


def test_only_exempt_backend_sites_are_unresolved():
    unresolved = {
        site_id for site_id, site, root in _backend_sites() if not _programs(site, root)
    }

    assert unresolved <= _NOT_GUEST_PROGRAMS.keys()


def test_backend_guest_programs_run_on_the_oldest_guest_python(tmp_path: Path):
    programs: dict[str, str] = {}
    for site_id, site, root in _backend_sites():
        if site_id not in _NOT_GUEST_PROGRAMS:
            programs.update({p.label: p.source for p in _programs(site, root) or []})

    assert len(programs) >= len(_RESOLVED)
    assert _violations(programs, tmp_path, frozenset()) == {}


def test_the_computer_use_native_driver_runs_on_the_oldest_guest_python(
    tmp_path: Path,
):
    modules = sorted(NATIVE_DRIVER.glob("*.py"))
    programs = {path.name: path.read_text(encoding="utf-8") for path in modules}
    siblings = frozenset(path.stem for path in modules)

    assert "linux.py" in programs
    assert _violations(programs, tmp_path, siblings) == {}


def test_the_desktop_test_programs_run_on_the_oldest_guest_python(tmp_path: Path):
    modules = sorted(DESKTOP_TEST_PROGRAMS.glob("*.py"))
    programs = {path.name: path.read_text(encoding="utf-8") for path in modules}

    assert {"fake_driver.py", "gtk_form.py", "qt_form.py"} <= programs.keys()
    assert _violations(programs, tmp_path, DESKTOP_TEST_PACKAGES) == {}
