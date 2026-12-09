"""The mutmut launcher against the pinned mutmut (requirements-dev.txt)."""

import ast
import importlib
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest

from repo_rules.mutation_skips import module_problems

MODULE = "pkg/mod.py"
SOURCE = """\
import functools
from typing import override


class Limit:
    @override
    def low(self, value):
        return value + 1

    @functools.lru_cache(maxsize=1)
    def high(self, value):
        return value - 1
"""
OPAQUE = (
    f"{MODULE}:11 Limit.high: mutmut never mutates it "
    "(decorated with @functools.lru_cache(...))"
)
#: Every mutmut function the launcher replaces: module, owner in it, name.
REPLACED = (
    ("mutmut.mutation.file_mutation", "MutationVisitor", "_skip_node_and_children"),
    ("mutmut.mutation.file_mutation", "", "function_trampoline_arrangement"),
    ("mutmut.utils.format_utils", "", "get_mutant_name"),
    ("mutmut.__main__", "", "get_mutant_name"),
    ("mutmut.mutation.file_mutation", "", "get_mutant_name"),
    ("mutmut.stats", "", "record_trampoline_hit"),
    ("mutmut.mutation.trampoline", "", "record_trampoline_hit"),
)
REPLACEMENTS = {
    "_skip_node_and_children": "skip_node_and_children",
    "function_trampoline_arrangement": "function_trampoline_arrangement",
    "get_mutant_name": "mutant_name",
    "record_trampoline_hit": "record_trampoline_hit",
}


@pytest.fixture(scope="module")
def launcher(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ModuleType]:
    """The launcher, imported where mutmut finds a configuration.

    mutmut reads its configuration on import, from the working directory; a
    project of its own keeps the test independent of where pytest runs.
    """
    project = tmp_path_factory.mktemp("project")
    (project / "pkg").mkdir()
    (project / "pyproject.toml").write_text(
        '[tool.mutmut]\nsource_paths = ["pkg"]\n', encoding="utf-8"
    )
    previous = Path.cwd()
    os.chdir(project)
    try:
        yield importlib.import_module("repo_rules.mutmut_launcher")
    finally:
        os.chdir(previous)


def _owners() -> list[tuple[object, str]]:
    owners: list[tuple[object, str]] = []
    for module_name, owner_name, name in REPLACED:
        module = importlib.import_module(module_name)
        owners.append((getattr(module, owner_name) if owner_name else module, name))
    return owners


@pytest.fixture
def installed(launcher: ModuleType, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Install the launcher's replacements for one test; teardown restores mutmut."""
    for owner, name in _owners():
        # Fails when the pinned mutmut no longer has the function.
        monkeypatch.setattr(owner, name, getattr(owner, name))
    scripts = str(launcher.SCRIPTS)
    monkeypatch.setattr(sys, "path", [*sys.path, scripts])
    monkeypatch.setenv("PYTHONPATH", scripts)
    launcher.install()
    return launcher


def _problems_of_a_run() -> tuple[list[str], str]:
    """Mutate SOURCE as mutmut does; return what mutation_skips reports and the code."""
    file_mutation = importlib.import_module("mutmut.mutation.file_mutation")
    mutated = file_mutation.mutate_file_contents(MODULE, SOURCE)
    codes = dict.fromkeys(mutated.mutant_names, 1)
    return module_problems(MODULE, SOURCE, codes), mutated.code


def test_install_replaces_every_function_in_the_pinned_mutmut(installed: ModuleType):
    for owner, name in _owners():
        assert vars(owner)[name] is getattr(installed, REPLACEMENTS[name]), name
    assert str(installed.SCRIPTS) not in sys.path
    assert os.environ["PYTHONPATH"] == ""


@pytest.mark.usefixtures("installed")
def test_a_transparently_decorated_method_is_mutated_and_an_opaque_one_reported():
    problems, code = _problems_of_a_run()

    assert problems == [OPAQUE]
    trampolines = [
        node
        for node in ast.walk(ast.parse(code))
        if isinstance(node, ast.FunctionDef) and node.name == "low"
    ]
    assert len(trampolines) == 1
    assert ast.unparse(trampolines[0].decorator_list[0]) == "override"


@pytest.mark.usefixtures("launcher")
def test_without_the_launcher_mutmut_leaves_the_decorated_method_out():
    problems, _ = _problems_of_a_run()

    assert problems == [
        (
            f"{MODULE}:7 Limit.low: decorated, and the run has no mutant of it: "
            "run mutmut through repo_rules.mutmut_launcher"
        ),
        OPAQUE,
    ]


def test_mutant_names_keep_the_runner_package_prefix(launcher: ModuleType):
    name = launcher.mutant_name(Path("src/runtime/__init__.py"), "x_f__mutmut_1")

    assert name == "src.runtime.x_f__mutmut_1"
    package_name = launcher._PackageModuleName(name)
    assert not package_name.startswith(launcher.PACKAGE_PREFIX)
    assert package_name.startswith("src.runtime")
