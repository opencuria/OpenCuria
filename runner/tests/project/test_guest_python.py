"""Every Python program the runner runs inside guests works on Python 3.8."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest

from src.services.sessions.desktop.clipboard_selection import build_guest_command
from tests.support.guest_python import (
    GuestProgram,
    GuestSite,
    UnresolvedProgramError,
    guest_sites,
    shell_python_programs,
    site_programs,
)
from tests.support.python38 import python38_grammar_errors, python38_violations

#: Guest Python sites the AST resolves: constants, module values, module
#: sources and the callers of a program parameter.
_RESOLVED = frozenset(
    {
        "runtime/artifacts/computer_use_artifact.py::_bridges_importable",
        "runtime/artifacts/manager.py::_ComputerUsePackage.argv",
        "runtime/artifacts/transfer.py::ArtifactTransfers._codex_guest_command",
        "runtime/base.py::RuntimeBackend.probe_managed_token",
        "runtime/managed_process.py::managed_argv",
        "runtime/managed_process.py::managed_close_argv",
        "runtime/managed_process.py::managed_isolated_argv",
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
    found = {site.id for site in guest_sites()}
    listed = _RESOLVED | _COMPUTED.keys() | _NOT_PROGRAMS.keys()

    assert len(listed) == len(_RESOLVED) + len(_COMPUTED) + len(_NOT_PROGRAMS)
    assert found - listed == set(), "new guest Python: check it and list it here"
    assert listed - found == set(), "stale guest Python sites"


def _programs_of(site: GuestSite) -> list[GuestProgram] | None:
    try:
        return site_programs(site)
    except UnresolvedProgramError:
        return None


def test_only_sites_the_ast_cannot_resolve_are_computed_or_exempt():
    unresolved = {site.id for site in guest_sites() if _programs_of(site) is None}

    assert unresolved == _COMPUTED.keys() | _NOT_PROGRAMS.keys()


def test_guest_programs_run_on_the_oldest_guest_python(tmp_path: Path):
    programs: dict[str, str] = {}
    for site in guest_sites():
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


def _messages(source: str) -> list[str]:
    return [re.sub(r"^line \d+: ", "", v) for v in python38_violations(source)]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "from typing import TYPE_CHECKING\n"
            "if TYPE_CHECKING:\n"
            "    from typing import TypeGuard\n"
            "else:\n"
            "    from typing import Self\n"
            "def f():\n"
            "    from typing import ParamSpec\n",
            [
                "typing.Self is not verified for Python 3.8",
                "typing.ParamSpec is not verified for Python 3.8",
            ],
            id="typing-names-outside-type-checking",
        ),
        pytest.param(
            "import os, shutil\n"
            "os.path.join\n"
            "os.path.splitroot\n"
            "shutil.which\n"
            "os.waitstatus_to_exitcode(0)\n",
            [
                "os.path.splitroot is not verified for Python 3.8",
                "os.waitstatus_to_exitcode is not verified for Python 3.8",
            ],
            id="module-attributes",
        ),
        pytest.param(
            "import tomllib, functools\nfrom src.x import y\nfrom . import z\nimport Xlib\n",
            [
                "module tomllib is not verified for Python 3.8",
                "module functools is not verified for Python 3.8",
                "module src.x is not verified for Python 3.8",
                "relative import in a standalone guest program",
            ],
            id="modules",
        ),
        pytest.param(
            "len(anext(aiter([])))\nraise ExceptionGroup('e', [])\n",
            [
                "name anext is not a Python 3.8 builtin",
                "name aiter is not a Python 3.8 builtin",
                "name ExceptionGroup is not a Python 3.8 builtin",
            ],
            id="builtins",
        ),
        pytest.param(
            "match x:\n    case 1:\n        pass\n",
            [
                "Pattern matching is only supported in Python 3.10 and greater (Python 3.8 grammar)"
            ],
            id="match-statement",
        ),
        pytest.param("y = (z := 1)\n", [], id="walrus-is-3.8"),
        pytest.param(
            "from collections.abc import Sequence\n"
            "A = list[int]\n"
            "B = Sequence[str]\n"
            "C = int | None\n"
            "import os\n"
            "D = os.O_RDONLY | os.O_NOFOLLOW\n"
            "def f(a: dict[str, int]) -> None:\n"
            "    b: list[int] = []\n",
            [
                "subscripted builtin generic (PEP 585) needs Python 3.9",
                "subscripted builtin generic (PEP 585) needs Python 3.9",
                "type union with | (PEP 604) needs Python 3.10",
                "subscripted builtin generic (PEP 585) needs Python 3.9",
            ],
            id="runtime-generics-and-unions",
        ),
        pytest.param(
            "from __future__ import annotations\n"
            "def f(a: dict[str, int] | None) -> list[int]:\n"
            "    return []\n"
            "class C:\n"
            "    b: tuple[int, ...] | None\n",
            [],
            id="postponed-annotations",
        ),
        pytest.param(
            "from dataclasses import dataclass\n"
            "@dataclass(slots=True)\n"
            "class C:\n"
            "    pass\n"
            "zip([], [], strict=True)\n",
            [
                "keyword slots is newer than Python 3.8",
                "keyword strict is newer than Python 3.8",
            ],
            id="keywords",
        ),
    ],
)
def test_python38_check_reports_what_python38_lacks(source: str, expected: list[str]):
    assert _messages(source) == expected


def test_python38_grammar_errors_cover_what_feature_version_accepts(tmp_path: Path):
    programs = {
        "with": "with (open('a') as f, open('b') as g):\n    pass\n",
        "decorator": "buttons = []\n@buttons[0].clicked\ndef f():\n    pass\n",
        "walrus": "y = (z := 1)\n",
    }

    errors = python38_grammar_errors(programs, tmp_path)

    assert all(python38_violations(code) == [] for code in programs.values())
    assert sorted(errors) == ["decorator", "with"]
    assert all(
        "Python 3.8" in message for found in errors.values() for message in found
    )


def test_shell_programs_come_from_python_dash_c_only():
    command = "command -v python3 >/dev/null && python3 -u -c 'print(1)'; true"

    assert shell_python_programs(command) == ["print(1)"]
    with pytest.raises(UnresolvedProgramError, match="runs no -c program"):
        shell_python_programs("python3 - <<'EOF'\nprint(1)\nEOF\n")


def test_sites_are_found_in_argv_shell_strings_sources_and_scripts(tmp_path: Path):
    root = tmp_path / "src"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "mod.py").write_text(
        '"""Docstrings that mention python3 -c are not programs."""\n'
        "from pathlib import Path\n"
        "ARGV = ('python3', '-I', '-c', 'import os')\n"
        "INTERPRETER = 'python3'\n"
        "def local():\n"
        "    code = 'import sys'\n"
        "    return ['setsid', '/usr/bin/python3', '-u', '-c', code]\n"
        "def shell():\n"
        "    return ['sh', '-c', 'python3 -c \"import json\" || true']\n"
        "def computed(x):\n"
        "    return f'timeout 1 python3 -c {x}'\n"
        "def source():\n"
        "    return Path(__file__).read_text()\n"
    )
    (root / "run.sh").write_text("python3 - <<'EOF'\nprint(1)\nEOF\n")

    sites = guest_sites(root)

    assert [(site.id, site.kind) for site in sites] == [
        ("pkg/mod.py::<module>", "argv"),
        ("pkg/mod.py::<module>", "interpreter"),
        ("pkg/mod.py::local", "argv"),
        ("pkg/mod.py::shell", "shell"),
        ("pkg/mod.py::computed", "shell"),
        ("pkg/mod.py::source", "source"),
        ("run.sh::<module>", "asset"),
    ]
    resolved = [sites[0], sites[2], sites[3]]
    programs = [[p.source for p in site_programs(site, root)] for site in resolved]
    assert programs == [["import os"], ["import sys"], ["import json"]]
    for site in [sites[1], sites[4], sites[6]]:
        with pytest.raises(UnresolvedProgramError, match="computed"):
            site_programs(site, root)
