"""A broken provider response must never turn the audit green."""

import json
import sys
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from repo_rules import python_audit as policy

ALIAS = "GHSA-2345-6789-cfgh"
REQUIREMENTS = Path("backend/requirements.txt")


def _output(document, code=0):
    return CompletedProcess([], code, json.dumps(document).encode(), b"")


def _report():
    issue = {"id": "test", "aliases": [ALIAS]}
    package = {"name": "example", "version": "1", "vulns": [issue]}
    return {"dependencies": [package]}


@pytest.mark.parametrize(
    ("level", "expected"),
    [
        ("low", True),
        ("medium", True),
        ("high", False),
        ("critical", False),
        ("unknown", False),
    ],
)
def test_keeps_the_inventory_and_every_severity(tmp_path, monkeypatch, level, expected):
    def answer(argv, *args, **kwargs):
        if argv[0] == "curl":
            assert argv[-1] == f"https://api.github.com/advisories/{ALIAS}"
            return _output({"ghsa_id": ALIAS, "severity": level})
        assert "--strict" in argv
        return _output(_report(), 1)

    policy.severity.cache_clear()
    monkeypatch.setattr(policy, "run_program", answer)
    assert policy.audit(REQUIREMENTS, tmp_path) is expected
    saved = json.loads((tmp_path / "backend-requirements.txt.json").read_text())
    assert saved["dependencies"][0]["vulns"][0]["severity"] == level


def test_unrated_and_missing_advisories_require_review(monkeypatch, capsys):
    refused = CompletedProcess([], 22, b"", b"curl: (22) error: 403\n")
    policy.severity.cache_clear()
    monkeypatch.setattr(policy, "run_program", lambda *a, **k: refused)
    assert policy.classify({"id": ALIAS}) == "unknown"
    assert capsys.readouterr().err == f"No rating for {ALIAS}: curl: (22) error: 403\n"
    assert policy.classify({"id": "unclassified"}) == "unknown"


@pytest.mark.parametrize(
    ("token", "config"),
    [("t0ken", b'header = "Authorization: Bearer t0ken"'), ("", b"")],
)
def test_only_the_lookup_gets_the_token_and_not_in_its_arguments(
    tmp_path, monkeypatch, token, config
):
    calls = []

    def answer(argv, *args, stdin=None, **kwargs):
        calls.append((argv, stdin))
        if argv[0] == "curl":
            return _output({"ghsa_id": ALIAS, "severity": "low"})
        return _output(_report(), 1)

    policy.severity.cache_clear()
    monkeypatch.setenv("GH_TOKEN", token)
    monkeypatch.setattr(policy, "run_program", answer)
    assert policy.audit(REQUIREMENTS, tmp_path)

    (audit, _), (lookup, stdin) = calls
    assert audit[:2] == ["env", "--unset=GH_TOKEN"]
    assert (lookup[-3:-1], stdin) == (["--config", "-"], config)
    assert "t0ken" not in "".join(audit + lookup)


@pytest.mark.parametrize(
    "first",
    [
        _output({}, 2),
        _output({"dependencies": []}),
        _output({"dependencies": [{"skip_reason": "unavailable"}]}),
        _output({"dependencies": [{"version": "1", "vulns": []}]}, 1),
        CompletedProcess([], 0, b"not-json", b""),
        CompletedProcess([], 1, b"", b""),
    ],
)
def test_incomplete_audits_block_but_do_not_hide_later_reports(
    tmp_path, monkeypatch, first
):
    clean = _output({"dependencies": [{"name": "lib", "version": "1", "vulns": []}]})
    reports = iter([first, clean])
    monkeypatch.setattr(policy, "run_program", lambda *args: next(reports))
    args = ["gate", "--reports", str(tmp_path), "bad.txt", "clean.txt"]
    monkeypatch.setattr(sys, "argv", args)
    assert policy.main() == 1
    assert (tmp_path / "clean.txt.json").is_file()


def test_hashed_locks_include_build_tools_without_pip_resolution(tmp_path, monkeypatch):
    def answer(argv, *args, **kwargs):
        assert {"--disable-pip", "--require-hashes"}.issubset(argv)
        pkg = {"name": "setuptools", "version": "84.2.1", "vulns": []}
        return _output({"dependencies": [pkg]})

    monkeypatch.setattr(policy, "run_program", answer)
    assert policy.audit(Path("runner/requirements-build.lock"), tmp_path)
