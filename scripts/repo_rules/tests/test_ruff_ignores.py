from pathlib import Path

from repo_rules.ruff_ignores import (
    Finding,
    PerFileIgnore,
    ignore_problems,
    per_file_ignores,
    ruff_findings,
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
        "ruff.toml: 'app/orphan.py' owns a banned API but no comment above names it",
    ]


def test_ruff_reports_what_the_per_file_ignores_would_hide(tmp_path: Path):
    (tmp_path / "ruff.toml").write_text(
        'target-version = "py310"\n'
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
