from pathlib import Path

from repo_rules.ruff_ignores import (
    Finding,
    PerFileIgnore,
    convention_problems,
    ignore_problems,
    per_file_ignores,
    project_config_problems,
    project_problems,
    ruff_findings,
    selection,
    shared_config_problems,
)

CONFIG = """\
line-length = 88

[lint.per-file-ignores]
"**/tests/**" = [
  "S101",    # assert is how pytest checks
  "D",
]
# Local stubs mirror the names of the libraries they type.
"typings/lib.pyi" = ["A001", "N802"]
# Owners of banned APIs (TID251): only the API the comment names.
# httpx.Client/AsyncClient: provider requests.
"app/egress.py" = ["TID251"]
# urllib.request: scripts that run before any venv exists
# (two of them share this comment).
"scripts/a.py" = ["TID251"]
"scripts/b.py" = ["TID251"]

"app/orphan.py" = ["TID251"]

[lint.pylint]
max-args = 5
"""


def _banned(path: str, api: str) -> Finding:
    return Finding(path, "TID251", f"`{api}` is banned: reason")


def test_entries_keep_their_codes_and_owners_their_apis():
    assert per_file_ignores(CONFIG) == [
        PerFileIgnore("**/tests/**", ("S101", "D"), None),
        PerFileIgnore("typings/lib.pyi", ("A001", "N802"), None),
        PerFileIgnore(
            "app/egress.py",
            ("TID251",),
            frozenset({"httpx.Client", "httpx.AsyncClient"}),
        ),
        PerFileIgnore("scripts/a.py", ("TID251",), frozenset({"urllib.request"})),
        PerFileIgnore("scripts/b.py", ("TID251",), frozenset({"urllib.request"})),
        PerFileIgnore("app/orphan.py", ("TID251",), None),
    ]


def test_entries_that_name_no_file_or_suppress_nothing_are_stale():
    ignores = per_file_ignores(CONFIG)[:2]
    files = ["app/tests/test_x.py", "app/x.py"]
    findings = [
        Finding("app/tests/test_x.py", "S101", "assert"),
        Finding("app/tests/test_x.py", "DJ001", "not a pydocstyle code"),
        Finding("app/x.py", "D103", "outside the glob"),
    ]

    assert ignore_problems(ignores, findings, files) == [
        "ruff.toml: '**/tests/**' ignores D, which reports nothing there; drop it",
        "ruff.toml: 'typings/lib.pyi' names no tracked Python file",
    ]
    findings.append(Finding("app/tests/test_x.py", "D103", "docstring"))
    assert ignore_problems(ignores[:1], findings, files) == []


def test_owners_use_only_the_api_their_comment_names():
    ignores = per_file_ignores(CONFIG)[2:]
    files = ["app/egress.py", "scripts/a.py", "scripts/b.py", "app/orphan.py"]
    findings = [
        _banned("app/egress.py", "httpx.Client"),
        _banned("app/egress.py", "time.sleep"),
        _banned("scripts/a.py", "urllib.request"),
        _banned("app/orphan.py", "pickle"),
    ]

    assert ignore_problems(ignores, findings, files) == [
        (
            "ruff.toml: 'app/egress.py' uses banned time.sleep; its comment owns only "
            "['httpx.AsyncClient', 'httpx.Client']"
        ),
        "ruff.toml: 'scripts/b.py' ignores TID251, which reports nothing there; drop it",
        "ruff.toml: 'app/orphan.py' ignores TID251 but no comment names the APIs it owns",
    ]


def test_ruff_reports_what_the_per_file_ignores_would_hide(tmp_path: Path):
    (tmp_path / "ruff.toml").write_text(
        'target-version = "py310"\n'
        "[lint]\n"
        'select = ["TID"]\n'
        "[lint.per-file-ignores]\n"
        '"backend/owner.py" = ["TID251"]\n'
        "[lint.flake8-tidy-imports.banned-api]\n"
        '"pickle".msg = "Unsafe."\n',
        encoding="utf-8",
    )
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "owner.py").write_text("import pickle\n", encoding="utf-8")

    findings = ruff_findings(["TID251"], tmp_path, ["backend"])

    assert findings == [
        Finding("backend/owner.py", "TID251", "`pickle` is banned: Unsafe.")
    ]


def test_only_rules_the_shared_selection_enables_count(tmp_path: Path):
    (tmp_path / "ruff.toml").write_text(
        'target-version = "py310"\n'
        "[lint]\n"
        'select = ["S", "PLR0911"]\n'
        'ignore = ["S105"]\n'
        "[lint.per-file-ignores]\n"
        '"**/tests/**" = ["S101", "S105", "PLR2004"]\n',
        encoding="utf-8",
    )
    tests = tmp_path / "app" / "tests"
    tests.mkdir(parents=True)
    (tests / "test_x.py").write_text(
        'PASSWORD = "hunter2"\n\n\ndef test_x(value):\n    assert value == 3\n',
        encoding="utf-8",
    )
    ignores = per_file_ignores((tmp_path / "ruff.toml").read_text(encoding="utf-8"))

    findings = ruff_findings({"S101", "S105", "PLR2004"}, tmp_path, ["app"])

    assert [f.code for f in findings] == ["S101"]
    assert ignore_problems(ignores, findings, ["app/tests/test_x.py"]) == [
        "ruff.toml: '**/tests/**' ignores S105, which reports nothing there; drop it",
        "ruff.toml: '**/tests/**' ignores PLR2004, which reports nothing there; drop it",
    ]


def test_the_selection_follows_ruff_prefixes():
    enabled = selection(
        '[lint]\nselect = ["D", "C90", "PLR0911"]\nextend-select = ["S"]\n'
        'ignore = ["D105", "S1"]\n'
    )

    assert [enabled(code) for code in ("D103", "D105", "C901", "PLR0911")] == [
        True,
        False,
        True,
        True,
    ]
    assert [enabled(code) for code in ("PLR2004", "S105", "S603", "DJ001")] == [
        False,
        False,
        True,
        False,
    ]


def test_the_selection_counts_every_key_ruff_reads_ignores_from():
    for config in (
        '[lint]\nselect = ["C90", "S"]\nextend-ignore = ["C901"]\n',
        'ignore = ["C901"]\n[lint]\nselect = ["C90", "S"]\n',
        'extend-ignore = ["C9"]\nselect = ["C90", "S"]\n',
    ):
        enabled = selection(config)

        assert (enabled("C901"), enabled("S603")) == (False, True), config


def test_the_shared_configuration_holds_only_settings_the_checks_read():
    assert shared_config_problems(CONFIG) == []
    assert (
        shared_config_problems(
            '[lint]\nselect = ["E"]\npreview = true\n'
            '[lint.flake8-tidy-imports.banned-api]\n"pickle".msg = "Unsafe."\n'
        )
        == []
    )

    loose = {
        '[lint]\nextend-ignore = ["C901"]\n': "lint.extend-ignore",
        '[lint.extend-per-file-ignores]\n"a.py" = ["S603"]\n': (
            "lint.extend-per-file-ignores.a.py"
        ),
        'ignore = ["C901"]\n': "ignore",
        '[per-file-ignores]\n"a.py" = ["S603"]\n': "per-file-ignores.a.py",
        '[lint]\nexclude = ["src/**"]\n': "lint.exclude",
        'exclude = ["src/**"]\n': "exclude",
        "[lint.pylint]\nallow-magic-value-types = []\n": (
            "lint.pylint.allow-magic-value-types"
        ),
    }
    for text, key in loose.items():
        assert shared_config_problems(text) == [
            (
                f"ruff.toml: setting {key!r} is not one the stale checks and the "
                "ratchets read; use lint.ignore or [lint.per-file-ignores]"
            )
        ], text


def test_the_shared_configuration_keeps_the_pep257_docstring_convention():
    assert convention_problems('[lint.pydocstyle]\nconvention = "pep257"\n') == []

    # The verifier's probe: google switches off D401 and turns D400 into D415.
    assert convention_problems('[lint.pydocstyle]\nconvention = "google"\n') == [
        "ruff.toml: lint.pydocstyle.convention is 'google'; SPEC 6 pins 'pep257'"
    ]
    assert convention_problems('[lint]\nselect = ["D"]\n') == [
        "ruff.toml: lint.pydocstyle.convention is None; SPEC 6 pins 'pep257'"
    ]


def test_per_file_ignores_outside_their_table_form_are_reported():
    inline = '[lint]\nper-file-ignores = { "a.py" = ["S603"] }\n'
    dotted = '[lint]\nper-file-ignores."a.py" = ["S603"]\n'

    for text in (inline, dotted):
        assert shared_config_problems(text) == [
            (
                "ruff.toml: write each per-file ignore as a "
                '"<glob>" = [...] line of the [lint.per-file-ignores] table'
            )
        ], text


def test_projects_only_extend_the_shared_configuration():
    good = {
        "extend": "../ruff.toml",
        "target-version": "py311",
        "extend-exclude": ["*/migrations/*"],
        "lint": {"isort": {"known-first-party": ["apps"]}},
    }
    assert project_config_problems("backend/pyproject.toml", good) == []
    assert (
        project_config_problems("packages/x/ruff.toml", {"extend": "../../ruff.toml"})
        == []
    )

    loose = {
        "extend": "ruff.toml",
        "extend-exclude": ["*/migrations/*", "src/old_dir/*"],
        "lint": {
            "extend-ignore": ["C901"],
            "extend-per-file-ignores": {"src/main.py": ["S603"]},
            "mccabe": {"max-complexity": 20},
        },
    }

    assert project_config_problems("runner/pyproject.toml", loose) == [
        "runner/pyproject.toml: Ruff must extend '../ruff.toml'",
        "runner/pyproject.toml: extend-exclude 'src/old_dir/*' is not a migrations folder",
        (
            "runner/pyproject.toml: Ruff setting 'lint.extend-ignore' belongs in "
            "ruff.toml (projects set only ['extend', 'extend-exclude', "
            "'lint.isort.known-first-party', 'target-version'])"
        ),
        (
            "runner/pyproject.toml: Ruff setting 'lint.extend-per-file-ignores.src/main.py' "
            "belongs in ruff.toml (projects set only ['extend', 'extend-exclude', "
            "'lint.isort.known-first-party', 'target-version'])"
        ),
        (
            "runner/pyproject.toml: Ruff setting 'lint.mccabe.max-complexity' belongs in "
            "ruff.toml (projects set only ['extend', 'extend-exclude', "
            "'lint.isort.known-first-party', 'target-version'])"
        ),
    ]


def test_project_configurations_are_found_in_pyproject_and_ruff_files():
    texts = {
        "ruff.toml": "[lint]\nselect = []\n",
        "a/pyproject.toml": '[tool.ruff]\nextend = "../ruff.toml"\nline-length = 100\n',
        "b/pyproject.toml": '[tool.pytest.ini_options]\naddopts = ["-q"]\n',
        "c/d/.ruff.toml": 'extend = "../../ruff.toml"\n',
        "e/ruff.toml": 'extend = "../ruff.toml"\n[lint]\nignore = ["D"]\n',
    }

    assert project_problems(texts) == [
        (
            "a/pyproject.toml: Ruff setting 'line-length' belongs in ruff.toml "
            "(projects set only ['extend', 'extend-exclude', "
            "'lint.isort.known-first-party', 'target-version'])"
        ),
        (
            "e/ruff.toml: Ruff setting 'lint.ignore' belongs in ruff.toml "
            "(projects set only ['extend', 'extend-exclude', "
            "'lint.isort.known-first-party', 'target-version'])"
        ),
    ]


TESTS_CONFIG = """\
[lint.per-file-ignores]
"**/tests/**" = [
  "S101",
  "TID251",  # httpx.Client/AsyncClient, libvirt, logging.getLogger: owner tests
]
"**/conftest.py" = ["S101", "TID251"]
"""


def test_entries_that_ignore_tid251_among_other_rules_name_their_apis_inline():
    ignores = per_file_ignores(TESTS_CONFIG)
    files = ["app/tests/test_x.py", "app/conftest.py"]
    findings = [
        Finding("app/tests/test_x.py", "S101", "assert"),
        _banned("app/tests/test_x.py", "httpx.AsyncClient"),
        _banned("app/tests/test_x.py", "libvirt"),
        _banned("app/tests/test_x.py", "time.sleep"),
        Finding("app/conftest.py", "S101", "assert"),
        _banned("app/conftest.py", "pickle"),
    ]

    assert ignores[0] == PerFileIgnore(
        "**/tests/**",
        ("S101", "TID251"),
        frozenset(
            {"httpx.Client", "httpx.AsyncClient", "libvirt", "logging.getLogger"}
        ),
    )
    assert ignore_problems(ignores, findings, files) == [
        (
            "ruff.toml: '**/tests/**' uses banned time.sleep; its comment owns only "
            "['httpx.AsyncClient', 'httpx.Client', 'libvirt', 'logging.getLogger']"
        ),
        "ruff.toml: '**/conftest.py' ignores TID251 but no comment names the APIs it owns",
    ]
