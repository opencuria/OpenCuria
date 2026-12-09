import re
from pathlib import Path

import pytest

from repo_rules.python38 import python38_grammar_errors, python38_violations


def _messages(source: str, local: frozenset[str] = frozenset()) -> list[str]:
    return [re.sub(r"^line \d+: ", "", v) for v in python38_violations(source, local)]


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
            "import os, shutil, asyncio\n"
            "os.path.join\n"
            "os.path.splitroot\n"
            "shutil.which\n"
            "os.waitstatus_to_exitcode(0)\n"
            "asyncio.to_thread(print)\n",
            [
                "os.path.splitroot is not verified for Python 3.8",
                "os.waitstatus_to_exitcode is not verified for Python 3.8",
                "asyncio.to_thread is not verified for Python 3.8",
            ],
            id="module-attributes",
        ),
        pytest.param(
            "import tomllib, graphlib\nfrom src.x import y\nfrom . import z\nimport Xlib\n",
            [
                "module tomllib is not verified for Python 3.8",
                "module graphlib is not verified for Python 3.8",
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
        pytest.param(
            "name = 'a.desktop'.removesuffix('.desktop').removeprefix('a')\n"
            "import pathlib\n"
            "pathlib.Path('a').is_relative_to('b')\n"
            "(7).bit_count()\n",
            [
                "method removeprefix needs Python 3.9",
                "method removesuffix needs Python 3.9",
                "method is_relative_to needs Python 3.9",
                "method bit_count needs Python 3.10",
            ],
            id="newer-methods",
        ),
    ],
)
def test_python38_check_reports_what_python38_lacks(source: str, expected: list[str]):
    assert _messages(source) == expected


def test_sibling_modules_of_a_program_may_be_imported():
    source = "from common import log\nimport tree\nfrom other import x\n"

    assert _messages(source, frozenset({"common", "tree"})) == [
        "module other is not verified for Python 3.8"
    ]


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
