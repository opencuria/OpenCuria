from pathlib import Path

import pytest

from repo_rules.guest_python import (
    ModuleConstants,
    UnresolvedProgramError,
    guest_sites,
    module_tree,
    shell_python_programs,
    site_programs,
)


def _write(root: Path, files: dict[str, str]) -> Path:
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def test_shell_programs_come_from_python_dash_c_and_quoted_here_documents():
    command = "command -v python3 >/dev/null && python3 -u -c 'print(1)'; true"
    script = "set -e\n/usr/bin/python3 - <<'CHECK'\nimport os\nCHECK\necho done\n"

    assert shell_python_programs(command) == ["print(1)"]
    assert shell_python_programs(script) == ["import os"]
    for unresolved in ["python3 - <<EOF\nprint($X)\nEOF\n", "python3 < run.py\n"]:
        with pytest.raises(UnresolvedProgramError, match="runs no -c program"):
            shell_python_programs(unresolved)


def test_sites_are_found_in_argv_shell_strings_sources_and_scripts(tmp_path: Path):
    root = _write(
        tmp_path / "src",
        {
            "pkg/mod.py": (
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
                "def native():\n"
                "    return {'args': ['-I', '-u', '-c', 'import re', 'x']}\n"
                "def shell_args():\n"
                "    return {'args': ['-c', 'printf %s x'], 'codex': ['-c', 'k=v']}\n"
            ),
            "run.sh": "python3 - <<'EOF'\nprint(1)\nEOF\n",
            "loop.sh": "python3 - <<EOF\nprint($N)\nEOF\n",
        },
    )

    sites = guest_sites(root)

    assert [(site.id, site.kind) for site in sites] == [
        ("pkg/mod.py::<module>", "argv"),
        ("pkg/mod.py::<module>", "interpreter"),
        ("pkg/mod.py::local", "argv"),
        ("pkg/mod.py::shell", "shell"),
        ("pkg/mod.py::computed", "shell"),
        ("pkg/mod.py::source", "source"),
        ("pkg/mod.py::native", "args"),
        ("loop.sh::<module>", "asset"),
        ("run.sh::<module>", "asset"),
    ]
    resolved = [sites[0], sites[2], sites[3], sites[6], sites[8]]
    programs = [[p.source for p in site_programs(site, root)] for site in resolved]
    assert programs == [
        ["import os"],
        ["import sys"],
        ["import json"],
        ["import re"],
        ["print(1)"],
    ]
    assert site_programs(sites[5], root)[0].source.startswith('"""Docstrings')
    for site in [sites[1], sites[4]]:
        with pytest.raises(UnresolvedProgramError, match="computed"):
            site_programs(site, root)
    with pytest.raises(UnresolvedProgramError, match="runs no -c program"):
        site_programs(sites[7], root)


def test_programs_resolve_through_constants_imports_and_callers(tmp_path: Path):
    root = _write(
        tmp_path / "apps",
        {
            "__init__.py": "",
            "limits.py": "MAX = 4 * 1024\nCHUNK = MAX // 2 - 1\nNAME = 'x'\n",
            "programs.py": (
                "from .limits import CHUNK, MAX as LIMIT\n"
                "from apps import limits\n"
                "HEADER = f'''LIMIT={LIMIT}\\nCHUNK={CHUNK}\\n'''\n"
                "PROGRAM = HEADER + r'''import os\n'''\n"
            ),
            "runner.py": (
                "from pathlib import Path\n"
                "from apps import limits\n"
                "from apps.programs import PROGRAM\n"
                "def run(program):\n"
                "    return ['python3', '-c', program]\n"
                "def both():\n"
                "    run(PROGRAM)\n"
                "def limits_source():\n"
                "    return ['python3', '-c', Path(limits.__file__).read_text()]\n"
            ),
        },
    )

    by_scope = {site.place.id: site for site in guest_sites(root)}

    assert [p.source for p in site_programs(by_scope["runner.py::run"], root)] == [
        "LIMIT=4096\nCHUNK=2047\nimport os\n"
    ]
    source = site_programs(by_scope["runner.py::limits_source"], root)
    assert source[0].label == "apps.limits"
    assert source[0].source.startswith("MAX = 4 * 1024")


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("A = 'a' + 'b'", "ab"),
        ("A = 6 * 7 - 2", 40),
        ("A = 7 // 2", 3),
        ("B = 1\nA = f'{B}x'", "1x"),
        ("A = f'{1!r}'", None),
        ("A = f'{1:>3}'", None),
        ("A = 'a' * 3", None),
        ("A = 'a' - 'b'", None),
        ("A = True", None),
        ("A = 1\nA = 2", None),
        ("A = B\nB = A", None),
        ("A = len('x')", None),
        ("A: str = 'typed'", "typed"),
        ("from missing import A", None),
    ],
)
def test_module_constants_evaluate_only_literals_and_their_arithmetic(
    tmp_path: Path, text: str, value: object
):
    root = _write(tmp_path / "pkg", {"mod.py": text + "\n"})

    assert ModuleConstants(module_tree(root)).value("pkg.mod", "A") == value
