import json
from pathlib import Path

import pytest

from repo_rules import coverage_floors
from repo_rules.coverage_floors import (
    Counts,
    Floors,
    file_counts,
    group_counts,
    groups_of,
    load_floors,
    problems,
    updated,
    write_floors,
)

ROOTS = (".", "apps", "apps/harness")


def report(files: dict[str, tuple[int, int, int, int]]) -> dict[str, object]:
    """Build a coverage.py JSON report: path -> (lines, covered, branches, covered)."""
    return {
        "files": {
            path: {
                "summary": {
                    "num_statements": statements,
                    "covered_lines": covered_lines,
                    "num_branches": branches,
                    "covered_branches": covered_branches,
                }
            }
            for path, (
                statements,
                covered_lines,
                branches,
                covered_branches,
            ) in files.items()
        },
        "totals": {},
    }


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("manage.py", ["total", "*"]),
        ("common/time.py", ["total", "common"]),
        ("apps/__init__.py", ["total", "apps", "apps/*"]),
        ("apps/accounts/api.py", ["total", "apps", "apps/accounts"]),
        (
            "apps/harness/services.py",
            ["total", "apps", "apps/harness", "apps/harness/*"],
        ),
        (
            "apps/harness/agents/base/runner.py",
            ["total", "apps", "apps/harness", "apps/harness/agents"],
        ),
        ("apps_extra/x.py", ["total", "apps_extra"]),
    ],
)
def test_a_file_belongs_to_the_total_and_one_group_per_package_root(path, expected):
    assert groups_of(path, ROOTS) == expected


def test_lines_and_branches_count_together_like_coverage_py():
    counts = file_counts(report({"apps\\a\\x.py": (10, 8, 4, 2)}))

    assert counts == {"apps/a/x.py": Counts(covered=10, measurable=14)}
    assert counts["apps/a/x.py"].floor() == 71
    assert counts["apps/a/x.py"].percent() == pytest.approx(71.43, abs=0.01)


def test_groups_sum_their_files_and_skip_groups_without_statements():
    counts = {
        "apps/__init__.py": Counts(0, 0),
        "apps/accounts/api.py": Counts(9, 10),
        "apps/accounts/models.py": Counts(1, 10),
        "common/time.py": Counts(5, 5),
    }

    groups = group_counts(counts, ROOTS)

    assert groups == {
        "total": Counts(15, 25),
        "apps": Counts(10, 20),
        "apps/accounts": Counts(10, 20),
        "common": Counts(5, 5),
    }


def test_coverage_within_one_point_above_its_floor_passes():
    measured = {"total": Counts(8_599, 10_000), "common": Counts(9_000, 10_000)}

    assert problems(measured, {"total": 85, "common": 89}) == []


def test_coverage_below_its_floor_fails():
    measured = {"total": Counts(8_499, 10_000)}

    assert problems(measured, {"total": 85}) == ["total: 84.99% is below its floor 85%"]


def test_coverage_more_than_one_point_above_its_floor_asks_to_raise_it():
    measured = {"total": Counts(8_601, 10_000)}

    assert problems(measured, {"total": 85}) == [
        "total: 86.01% is more than 1 point above its floor 85%, raise the floor to 86"
    ]


def test_exactly_one_point_above_and_exactly_at_the_floor_pass():
    assert problems({"total": Counts(86, 100)}, {"total": 85}) == []
    assert problems({"total": Counts(85, 100)}, {"total": 85}) == []


def test_measured_groups_need_a_floor_and_floors_need_measured_code():
    measured = {"total": Counts(1, 2), "apps/new": Counts(2, 3)}

    assert problems(measured, {"total": 50, "apps/gone": 70}) == [
        "apps/gone: no measured code, remove its floor",
        "apps/new: no floor, add 66 (measured 66.67%)",
    ]


def test_update_adds_and_raises_floors_but_never_lowers_one():
    measured = {
        "total": Counts(90, 100),
        "apps/a": Counts(50, 100),
        "apps/new": Counts(77, 100),
    }

    floors = updated(measured, {"total": 85, "apps/a": 60, "apps/gone": 10})

    assert floors == {"apps/a": 60, "apps/new": 77, "total": 90}
    assert problems(measured, floors) == ["apps/a: 50.00% is below its floor 60%"]


def test_floors_files_round_trip(tmp_path):
    path = tmp_path / "project.json"
    floors = Floors(package_roots=(".", "src"), floors={"total": 80, "src/a": 90})

    write_floors(path, floors)

    assert load_floors(path) == floors
    assert path.read_text(encoding="utf-8").endswith("}\n")


@pytest.mark.parametrize(
    "content",
    [
        {"package_roots": ".", "floors": {}},
        {"package_roots": [1], "floors": {}},
        {"package_roots": ["."], "floors": {"total": 80.5}},
        {"package_roots": ["."], "floors": {"total": True}},
        {"package_roots": ["."], "floors": []},
    ],
    ids=[
        "roots-not-a-list",
        "root-not-a-path",
        "float-floor",
        "bool-floor",
        "floors-list",
    ],
)
def test_malformed_floors_files_are_rejected(tmp_path, content):
    path = tmp_path / "project.json"
    path.write_text(json.dumps(content), encoding="utf-8")

    with pytest.raises(TypeError):
        load_floors(path)


def test_malformed_reports_are_rejected():
    with pytest.raises(TypeError):
        file_counts({"files": {"a.py": {"summary": {"num_statements": "3"}}}})
    with pytest.raises(TypeError):
        file_counts({"files": []})


def _project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, floors: dict[str, int]):
    monkeypatch.setattr(coverage_floors, "FLOORS_DIR", tmp_path)
    write_floors(tmp_path / "demo.json", Floors((".",), floors))
    path = tmp_path / "coverage.json"
    path.write_text(
        json.dumps(report({"pkg/a.py": (10, 9, 0, 0), "b.py": (10, 5, 0, 0)})),
        encoding="utf-8",
    )
    return path


def test_main_passes_on_matching_floors(tmp_path, monkeypatch, capsys):
    path = _project(tmp_path, monkeypatch, {"total": 70, "pkg": 90, "*": 50})

    assert coverage_floors.main(["demo", str(path)]) == 0
    assert capsys.readouterr().out == "coverage demo: 3 groups, 0 problems\n"


def test_main_reports_a_floor_below_coverage(tmp_path, monkeypatch, capsys):
    path = _project(tmp_path, monkeypatch, {"total": 71, "pkg": 88, "*": 50})

    assert coverage_floors.main(["demo", str(path)]) == 1
    assert capsys.readouterr().out == (
        "coverage demo pkg: 90.00% is more than 1 point above its floor 88%, "
        "raise the floor to 90\n"
        "coverage demo total: 70.00% is below its floor 71%\n"
        "coverage demo: 3 groups, 2 problems\n"
    )


def test_main_update_writes_raised_floors(tmp_path, monkeypatch, capsys):
    path = _project(tmp_path, monkeypatch, {"total": 60, "pkg": 95})

    assert coverage_floors.main(["demo", str(path), "--update"]) == 1
    assert load_floors(tmp_path / "demo.json").floors == {
        "*": 50,
        "pkg": 95,
        "total": 70,
    }
    assert "pkg: 90.00% is below its floor 95%" in capsys.readouterr().out
