"""Tests for the register of what is kept for older versions."""

import json
from dataclasses import replace
from datetime import date

import pytest

from repo_rules import compatibility
from repo_rules.compatibility import (
    MAX_ENTRIES,
    Entry,
    Register,
    RegisterError,
    overview,
    parse_register,
    problems_of,
    release_dates,
)
from repo_rules.word_ban import REGISTER, REGISTER_TABLE, marker

FRAMES = Entry("old-frames", "runner-broker", (1, 57), 2)
REGISTERED = Register(1, (FRAMES,))
TREE = {
    "runner/src/broker.py": f"import os\n# {marker('old-frames')}: no positions\n",
    "runner/tests/test_broker.py": f'"""{marker("old-frames")}"""\n',
}


def _entry(
    name="old-frames", boundary="runner-broker", since="1.57", removed="2.0", more=""
):
    return (
        f'[{REGISTER_TABLE}.{name}]\ngrenze = "{boundary}"\n'
        f'veraltet_seit = "{since}"\nentfernen_in = "{removed}"\n{more}'
    )


def test_the_register_names_the_major_and_its_entries():
    register = parse_register("hauptversion = 1\n" + _entry())

    assert register == REGISTERED
    assert register.names == {"old-frames"}
    assert parse_register("hauptversion = 3") == Register(3, ())


def test_an_entry_names_what_of_the_contracts_goes_with_it():
    parts = ("contracts/a.json: x", "contracts/b.json: y z")
    text = _entry(more=f"vertrag = {json.dumps(parts)}\n")

    register = parse_register(f"hauptversion = 1\n{text}")

    assert register.entries == (replace(FRAMES, contract_parts=parts),)


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("hauptversion = ", REGISTER),
        ("", "hauptversion is the number"),
        ("hauptversion = 0", "hauptversion is the number"),
        ("hauptversion = true", "hauptversion is the number"),
        ('hauptversion = "1"', "hauptversion is the number"),
        ("hauptversion = 1\nmajor = 2", "unknown key major"),
        (f"hauptversion = 1\n{REGISTER_TABLE} = 2", "one table per entry"),
        (f"hauptversion = 1\n[{REGISTER_TABLE}]\nx = 2", "x: needs exactly"),
        ("hauptversion = 1\n" + _entry(name="Old_frames"), "lower case words"),
        ("hauptversion = 1\n" + _entry(boundary="cloud"), "grenze is one of"),
        ("hauptversion = 1\n" + _entry(since="1"), "veraltet_seit names a release"),
        ("hauptversion = 1\n" + _entry(since="1.057"), "veraltet_seit names"),
        ("hauptversion = 1\n" + _entry(removed="2.1"), "names a major version"),
        ("hauptversion = 1\n" + _entry(removed="1.0"), "within a major version"),
        ("hauptversion = 1\n" + _entry(more='note = "x"\n'), "needs exactly"),
        *(
            (f"hauptversion = 1\n{_entry(more=f'vertrag = {parts}')}", "vertrag lists")
            for parts in ("[]", '"contracts/a.json: x"', '["a.json: x"]', "[1]")
        ),
    ],
)
def test_a_register_that_is_wrong_is_refused_with_the_reason(text, problem):
    with pytest.raises(RegisterError, match=problem):
        parse_register(text)


def test_every_problem_of_the_register_is_named_at_once():
    text = _entry(boundary="cloud") + _entry(name="old-rows", since="now")

    with pytest.raises(RegisterError) as error:
        parse_register(text)

    assert len(str(error.value).splitlines()) == 3


def test_a_registered_and_tested_path_has_no_problem():
    assert problems_of(REGISTERED, TREE) == []


@pytest.mark.parametrize(
    "path",
    [
        "install.sh",
        "webapp/src/a.vue",
        "packages/chat-core/src/a.ts",
        ".github/workflows/ci.yml",
    ],
)
def test_a_marker_nobody_registered_is_reported_in_every_language(path):
    text = f"x = 1  // {marker('old-frames')} {marker('forgotten')}\n"

    problems = problems_of(REGISTERED, {**TREE, path: text})

    assert any(p.startswith(f"{path}:1: forgotten") for p in problems)


def test_documentation_generated_and_binary_files_hold_no_marker():
    others = {
        "AGENTS.md": marker("forgotten"),
        "package-lock.json": marker("forgotten"),
        "scripts/repo_rules/tests/test_word_ban.py": marker("forgotten"),
        "webapp/public/icon.png": None,
    }

    assert problems_of(REGISTERED, {**TREE, **others}) == []


def test_an_entry_without_code_is_reported():
    tree = {"runner/tests/test_broker.py": TREE["runner/tests/test_broker.py"]}

    (problem,) = problems_of(REGISTERED, tree)

    assert "no code carries the marker of old-frames" in problem


@pytest.mark.parametrize(
    ("source", "test", "tested"),
    [
        ("runner/src/a.py", "runner/tests/test_a.py", True),
        ("runner/src/a.py", "backend/tests/test_a.py", False),
        ("webapp/src/a.ts", "webapp/src/a.test.ts", True),
        ("mobile/src/a.tsx", "mobile/src/a.test.tsx", True),
        ("packages/api/src/a.ts", "packages/api/test/a.ts", True),
        ("packages/api/src/a.ts", "packages/chat-core/src/a.test.ts", False),
        ("installer/update.sh", "scripts/test-install-update.sh", True),
        ("install.sh", "scripts/test-install.sh", True),
        ("backend/systemd/x.sh", "backend/tests/systemd/test_x.py", True),
        ("installer/update.sh", "backend/tests/test_update.py", False),
    ],
)
def test_every_area_that_serves_an_entry_tests_it(source, test, tested):
    problems = problems_of(
        REGISTERED, {source: marker("old-frames"), test: marker("old-frames")}
    )

    assert (problems == []) == tested
    assert tested or any("carries its marker" in problem for problem in problems)


def test_an_expired_entry_blocks_and_lists_every_place():
    problems = problems_of(replace(REGISTERED, major=2), TREE)

    assert problems == [
        f"{REGISTER}: old-frames (runner-broker) expired with 2.0; remove the entry and:",
        "  runner/src/broker.py:2",
        "  runner/tests/test_broker.py:1",
    ]


@pytest.mark.parametrize(("count", "fine"), [(MAX_ENTRIES, True), (16, False)])
def test_only_so_many_entries_may_be_open(count, fine):
    entries = tuple(replace(FRAMES, name=f"e{number}") for number in range(count))
    text = " ".join(marker(entry.name) for entry in entries)

    problems = problems_of(
        Register(1, entries), dict.fromkeys(["runner/src/a", "runner/tests/a"], text)
    )

    assert (problems == []) == fine
    assert fine or problems == [f"{REGISTER}: 16 entries are open, at most 15 may be"]


def test_the_overview_tells_age_and_expiry_with_the_oldest_first():
    newer = Entry("old-rows", "stored-data", (1, 60), 2)
    releases = {
        (1, 57): date(2026, 1, 1),
        (1, 58): date(2026, 1, 5),
        (1, 59): date(2026, 1, 9),
    }

    text = overview(Register(1, (newer, FRAMES)), releases, date(2026, 1, 11))

    assert "2 of at most 15" in text
    assert text.splitlines()[-2:] == [
        "| old-frames | runner-broker | 1.57 | 10 days, 2 releases since | 2.0 |",
        "| old-rows | stored-data | 1.60 | not released yet | 2.0 |",
    ]
    assert "|" not in overview(Register(1, ()), releases, date(2026, 1, 11))


def test_only_the_tags_of_main_releases_have_an_age():
    lines = ["v1.42 2026-01-05", "v1.43-dev.2 2026-01-06", "testflight 2026-01-06"]

    assert release_dates([*lines, "vnext 2026-01-07"]) == {(1, 42): date(2026, 1, 5)}


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """Replace the repository by the tree above with one registered path."""
    files = {**TREE, REGISTER: "hauptversion = 1\n" + _entry()}
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    monkeypatch.setattr(compatibility, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(compatibility, "tracked_files", lambda: sorted(files))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    return tmp_path


def test_the_command_shows_the_open_entries_also_in_the_summary(checkout, capsys):
    assert compatibility.main([]) == 0

    shown = capsys.readouterr().out
    assert "| old-frames | runner-broker | 1.57 |" in shown
    assert (checkout / "summary").read_text() == shown


def test_the_command_tries_a_major_version_out(checkout, capsys):
    assert compatibility.main(["--major", "2"]) == 1

    assert "  runner/src/broker.py:2" in capsys.readouterr().out


def test_the_command_reports_a_broken_register(checkout, capsys):
    (checkout / REGISTER).write_text("hauptversion = -1")

    assert compatibility.main([]) == 1
    assert "hauptversion is the number" in capsys.readouterr().out
