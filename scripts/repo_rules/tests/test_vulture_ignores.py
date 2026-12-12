from pathlib import Path

from repo_rules.vulture_ignores import (
    Finding,
    Ignores,
    decorators,
    ignores,
    project_problems,
    scopes,
    stale,
    vulture_findings,
)

PYPROJECT = """\
[tool.vulture]
paths = ["app"]
exclude = ["*/generated/*", "*/models.py"]
min_confidence = 60
ignore_decorators = ["@*.get", "@receiver"]
ignore_names = ["handle_*", "*Config", "ready"]
"""

MODULE = '''\
"""Routes and handlers."""


def used() -> None:
    """Called below."""


@router.get("/x")
def route() -> None:
    """Registered by decorator."""


def handle_created() -> None:
    """Dispatched by name."""


class AppsConfig:
    """Loaded by dotted path."""


used()
'''


def write_project(root: Path) -> Path:
    project = root / "backend"
    (project / "app").mkdir(parents=True)
    (project / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
    (project / "app" / "routes.py").write_text(MODULE, encoding="utf-8")
    return project


def test_the_configuration_names_its_patterns_and_scan_scopes():
    config = ignores(PYPROJECT)

    assert config == Ignores(
        ("handle_*", "*Config", "ready"),
        ("@*.get", "@receiver"),
        ("*/generated/*", "*/models.py"),
    )
    assert scopes(config) == [("*/generated/*", "*/models.py"), ("*/generated/*",)]
    assert scopes(Ignores((), (), ())) == [()]


def test_decorators_are_named_like_vulture_names_them():
    source = 'import x\n\n\n@app.get("/")\n@cache\nasync def f():\n    pass\n'

    assert decorators(source, 4) == {"@app.get", "@cache"}
    assert decorators(source, 6) == {"@app.get", "@cache"}
    assert decorators(source, 1) == set()


def test_patterns_that_match_no_finding_are_stale(tmp_path: Path):
    project = write_project(tmp_path)
    config = ignores(PYPROJECT)

    findings = vulture_findings(project, config.exclude)

    assert {f.name for f in findings} == {"route", "handle_created", "AppsConfig"}
    assert Finding("app/routes.py", 8, "route") in findings
    assert stale(config, findings, project) == [
        "ignore_names 'ready' hides nothing; drop it",
        "ignore_decorators '@receiver' hides nothing; drop it",
    ]


def test_a_project_is_checked_in_each_scope(tmp_path: Path):
    write_project(tmp_path)

    assert project_problems("backend", tmp_path) == [
        "backend/pyproject.toml: ignore_names 'ready' hides nothing; drop it",
        "backend/pyproject.toml: ignore_decorators '@receiver' hides nothing; drop it",
    ]
