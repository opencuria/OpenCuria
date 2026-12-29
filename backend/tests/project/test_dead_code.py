"""Dead code in the declarative modules the vulture gate leaves out.

``[tool.vulture]`` in pyproject.toml excludes, besides migrations, generated
code and vendored skill folders, the modules whose fields, options and settings frameworks read by name:
ORM models, API schemas, admin registrations and ``config/settings``. Vulture
would report every field there, so the gate cannot scan them. This test scans
the production code again with the same configuration, those modules
included, and fails on anything else vulture finds in them: functions,
methods, classes, properties, attributes, imports, module constants and
unreachable code. Exempt are only the declarations: assignments in a class
body (fields, ``Meta`` and admin options), the upper-case names of
``config/settings`` (the only names Django reads as settings) and the model
classes Django registers (a table may be used by raw SQL only); any other
class of an ORM module, a pydantic model too, is code.
"""

from __future__ import annotations

import ast
import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path

from django.apps import apps
from vulture import Vulture

BACKEND_ROOT = Path(__file__).resolve().parents[2]
#: Excludes that are written by tools or vendored, not declarations: never scanned.
GENERATED = ("*/migrations/*", "*/generated/*", "*/bundled/skills/*")
SETTINGS = "*/config/settings/*"
MODELS = ("*/models.py", "*/models/*")


@dataclass(frozen=True)
class Scan:
    """What vulture finds in the declarative modules."""

    dead: list[str]
    declarations: int


def _matches(path: Path, patterns: Iterable[str]) -> bool:
    return any(fnmatch(str(path), pattern) for pattern in patterns)


def _first_line(node: ast.ClassDef) -> int:
    """Return the line vulture reports a class at (its first decorator)."""
    return min([node.lineno, *(item.lineno for item in node.decorator_list)])


def _assignments(body: Iterable[ast.stmt], *, upper_only: bool) -> set[int]:
    lines: set[int] = set()
    for statement in body:
        if isinstance(statement, ast.Assign):
            targets = statement.targets
        elif isinstance(statement, ast.AnnAssign):
            targets = [statement.target]
        else:
            continue
        for target in targets:
            for name in ast.walk(target):
                if isinstance(name, ast.Name) and (not upper_only or name.id.isupper()):
                    lines.add(name.lineno)
    return lines


def _module(root: Path, path: Path) -> str:
    """Return the dotted module name of a file below *root*."""
    parts = path.relative_to(root).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def registered_models() -> frozenset[str]:
    """Return the dotted names of the model classes Django registers."""
    return frozenset(
        f"{model.__module__}.{model.__name__}" for model in apps.get_models()
    )


def declaration_lines(path: Path, root: Path, models: frozenset[str]) -> set[int]:
    """Return the lines of a declarative module that hold declarations."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    module = _module(root, path)
    lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            lines |= _assignments(node.body, upper_only=False)
            if _matches(path, MODELS) and f"{module}.{node.name}" in models:
                lines.add(_first_line(node))
    if _matches(path, (SETTINGS,)):
        lines |= _assignments(tree.body, upper_only=True)
    return lines


def scan(root: Path, config: dict[str, object], models: frozenset[str]) -> Scan:
    """Run vulture over *root* as ``[tool.vulture]`` says, declarative modules included.

    *models* are the dotted names of the registered model classes.
    """
    excludes = _strings(config, "exclude")
    vulture = Vulture(
        ignore_names=_strings(config, "ignore_names"),
        ignore_decorators=_strings(config, "ignore_decorators"),
    )
    vulture.scavenge(
        [str(root / path) for path in _strings(config, "paths")],
        exclude=[pattern for pattern in excludes if pattern in GENERATED],
    )
    declarative = [pattern for pattern in excludes if pattern not in GENERATED]
    minimum = config.get("min_confidence", 0)
    assert isinstance(minimum, int)
    dead: list[str] = []
    declarations = 0
    for item in vulture.get_unused_code(min_confidence=minimum):
        if not _matches(item.filename, declarative):
            continue  # the vulture gate reports it
        if item.first_lineno in declaration_lines(item.filename, root, models):
            declarations += 1
            continue
        relative = item.filename.relative_to(root)
        dead.append(f"{relative}:{item.first_lineno}: {item.message}")
    return Scan(dead, declarations)


def _strings(config: dict[str, object], key: str) -> Sequence[str]:
    values = config.get(key, [])
    assert isinstance(values, list)
    return [str(value) for value in values]


def _vulture_config() -> dict[str, object]:
    text = (BACKEND_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    config = tomllib.loads(text)["tool"]["vulture"]
    assert isinstance(config, dict)
    return config


def test_declarative_modules_hold_nothing_but_declarations() -> None:
    result = scan(BACKEND_ROOT, _vulture_config(), registered_models())

    assert not result.dead, "\n".join(result.dead)
    # Every field is an unused name to vulture: none means nothing was scanned.
    assert result.declarations > 100


def test_the_scan_reports_code_and_keeps_declarations(tmp_path: Path) -> None:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "models.py").write_text(
        "from django.db import models\n"
        "LIMIT = 3\n"
        "class Lease(models.Model):\n"
        "    key = models.IntegerField()\n"
        "    def renew(self):\n"
        "        return 1\n"
        "class Helper:\n"
        "    pass\n"
        "class LeaseOut(BaseModel):\n"
        "    key: int\n",
        encoding="utf-8",
    )
    (tmp_path / "config" / "settings").mkdir(parents=True)
    (tmp_path / "config" / "settings" / "base.py").write_text(
        "DEBUG = False\nhelper_value = 1\n", encoding="utf-8"
    )
    (tmp_path / "app" / "migrations").mkdir()
    (tmp_path / "app" / "migrations" / "0001_initial.py").write_text(
        "def forwards():\n    return 1\n", encoding="utf-8"
    )
    (tmp_path / "app" / "services.py").write_text(
        "def unused():\n    return 2\n", encoding="utf-8"
    )
    config: dict[str, object] = {
        "paths": ["app", "config"],
        "exclude": ["*/migrations/*", "*/models.py", SETTINGS],
        "min_confidence": 60,
    }

    result = scan(tmp_path, config, frozenset({"app.models.Lease"}))

    assert result.dead == [
        "app/models.py:2: unused variable 'LIMIT'",
        "app/models.py:5: unused method 'renew'",
        "app/models.py:7: unused class 'Helper'",
        "app/models.py:9: unused class 'LeaseOut'",
        "config/settings/base.py:2: unused variable 'helper_value'",
    ]
    # key, Lease, LeaseOut.key and DEBUG; services.py is the gate's, migrations
    # are skipped.
    assert result.declarations == 4


def test_registered_models_name_every_installed_model() -> None:
    models = registered_models()

    assert "apps.accounts.models.User" in models
    assert "apps.runners.models.images.ImageDefinition" in models
