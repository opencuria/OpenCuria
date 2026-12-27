"""Every Python program the runner runs inside guests works on Python 3.8.

The checker is shared with the repository rules (scripts/repo_rules), which
check the backend's guest programs and the Computer Use native driver; the
runner's programs need its module values, so the runner checks them here.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from repo_rules.guest_python import (
    GuestProgram,
    GuestSite,
    UnresolvedProgramError,
    guest_sites,
    shell_python_programs,
    site_programs,
)
from repo_rules.python38 import python38_grammar_errors, python38_violations

from src.services.sessions.desktop.clipboard_selection import build_guest_command

SRC = Path(__file__).resolve().parents[2] / "src"

#: Guest Python sites the AST resolves: constants, module values, module
#: sources and the callers of a program parameter.
_RESOLVED = frozenset(
    {
        "runtime/artifacts/computer_use_artifact.py::_bridges_importable",
        "runtime/artifacts/manager.py::_ComputerUsePackage.argv",
        "runtime/artifacts/transfer.py::ArtifactTransfers._codex_guest_command",
        "runtime/managed_process.py::guest_token_argv",
        "runtime/managed_process.py::managed_argv",
        "runtime/managed_process.py::managed_close_argv",
        "runtime/managed_process.py::managed_status_argv",
        "runtime/managed_process.py::relay_argv",
        "services/editor_protocol.py::editor_command",
        "services/sessions/desktop/clipboard_selection.py::guest_source",
        "services/sessions/desktop/leases.py::DesktopLeases._verify_binding",
        "services/sessions/desktop/process.py::DesktopProcesses._is_desktop_session_live",
        "services/sessions/streams/tcp_relay.py::<module>",
    }
)
#: Sites that build their program at run time, with the programs they build.
_COMPUTED: dict[str, Callable[[], list[str]]] = {
    "services/sessions/desktop/clipboard_selection.py::build_guest_command": (
        lambda: shell_python_programs(build_guest_command(shift=False))
    ),
}
#: Interpreter names that run no program.
_NOT_PROGRAMS = {
    "runtime/qemu/windows_media.py::<module>": "MSYS2 package list of Windows guests",
}


def test_every_guest_python_site_is_listed():
    found = {site.id for site in guest_sites(SRC)}
    listed = _RESOLVED | _COMPUTED.keys() | _NOT_PROGRAMS.keys()

    assert len(listed) == len(_RESOLVED) + len(_COMPUTED) + len(_NOT_PROGRAMS)
    assert found - listed == set(), "new guest Python: check it and list it here"
    assert listed - found == set(), "stale guest Python sites"


def _programs_of(site: GuestSite) -> list[GuestProgram] | None:
    try:
        return site_programs(site, SRC, import_values=True)
    except UnresolvedProgramError:
        return None


def test_only_sites_the_ast_cannot_resolve_are_computed_or_exempt():
    unresolved = {site.id for site in guest_sites(SRC) if _programs_of(site) is None}

    assert unresolved == _COMPUTED.keys() | _NOT_PROGRAMS.keys()


def test_guest_programs_run_on_the_oldest_guest_python(tmp_path: Path):
    programs: dict[str, str] = {}
    for site in guest_sites(SRC):
        for program in _programs_of(site) or []:
            assert programs.setdefault(program.label, program.source) == program.source
    for site_id, build in _COMPUTED.items():
        programs.update({f"{site_id}[{i}]": code for i, code in enumerate(build())})

    grammar = python38_grammar_errors(programs, tmp_path)
    violations = {
        label: python38_violations(code) + grammar.get(label, [])
        for label, code in programs.items()
    }

    assert {label: found for label, found in violations.items() if found} == {}
