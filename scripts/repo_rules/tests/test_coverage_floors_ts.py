import json
from pathlib import Path

import pytest

from repo_rules import coverage_floors, coverage_floors_ts
from repo_rules.coverage_floors import Counts, Floors, write_floors
from repo_rules.coverage_floors_ts import (
    METRICS,
    RUNS,
    Run,
    check_run,
    file_counts,
    measured_groups,
)

WORKSPACE = Path("/repo/webapp")


def metric(covered: int, total: int) -> dict[str, object]:
    """One metric of an Istanbul json-summary entry."""
    pct = 100 * covered / total if total else 100
    return {"total": total, "covered": covered, "skipped": 0, "pct": pct}


def entry(
    lines: tuple[int, int],
    statements: tuple[int, int] = (0, 0),
    functions: tuple[int, int] = (0, 0),
    branches: tuple[int, int] = (0, 0),
) -> dict[str, object]:
    """A json-summary entry from (covered, total) pairs."""
    return {
        "lines": metric(*lines),
        "statements": metric(*statements),
        "functions": metric(*functions),
        "branches": metric(*branches),
    }


def summary(files: dict[str, dict[str, object]]) -> dict[str, object]:
    """A json-summary report of absolute paths below WORKSPACE."""
    report: dict[str, object] = {"total": entry((1, 1))}
    report.update({f"{WORKSPACE}/{path}": value for path, value in files.items()})
    return report


def test_every_metric_of_every_file_counts_relative_to_the_workspace():
    counts = file_counts(
        summary({"src/lib/a.ts": entry((8, 10), (9, 12), (2, 3), (1, 4))}),
        WORKSPACE,
    )

    assert counts == {
        "src/lib/a.ts": {
            "lines": Counts(8, 10),
            "statements": Counts(9, 12),
            "functions": Counts(2, 3),
            "branches": Counts(1, 4),
        }
    }


def test_the_report_total_is_not_a_file():
    assert file_counts(summary({}), WORKSPACE) == {}


def test_a_file_outside_the_workspace_fails():
    with pytest.raises(ValueError, match="outside the run's workspace"):
        file_counts({"/repo/mobile/src/a.ts": entry((1, 1))}, WORKSPACE)


@pytest.mark.parametrize("value", [None, 1.5, True, "3"])
def test_counts_must_be_integers(value: object):
    report = summary({"src/a.ts": entry((1, 1))})
    lines = report[f"{WORKSPACE}/src/a.ts"]
    assert isinstance(lines, dict)
    lines["lines"] = {"covered": value, "total": 2}

    with pytest.raises(TypeError, match="integer covered count"):
        file_counts(report, WORKSPACE)


def test_a_missing_metric_fails():
    report = summary({"src/a.ts": {"lines": metric(1, 1)}})

    with pytest.raises(TypeError, match=r"src/a\.ts branches must be a JSON object"):
        file_counts(report, WORKSPACE)


def test_groups_are_named_per_metric_and_skip_metrics_without_anything_to_measure():
    counts = file_counts(
        summary(
            {
                "src/lib/a.ts": entry((8, 10), (8, 10), (1, 2), (0, 0)),
                "src/lib/b.ts": entry((2, 10), (2, 10), (1, 2), (3, 4)),
                "src/main.ts": entry((5, 5), (5, 5), (1, 1), (0, 0)),
                "build/vite.ts": entry((0, 4), (0, 4), (0, 1), (0, 0)),
            }
        ),
        WORKSPACE,
    )

    measured = measured_groups(counts, ("src",))

    assert measured == {
        "total:lines": Counts(15, 29),
        "total:statements": Counts(15, 29),
        "total:functions": Counts(3, 6),
        "total:branches": Counts(3, 4),
        "src/lib:lines": Counts(10, 20),
        "src/lib:statements": Counts(10, 20),
        "src/lib:functions": Counts(2, 4),
        "src/lib:branches": Counts(3, 4),
        "src/*:lines": Counts(5, 5),
        "src/*:statements": Counts(5, 5),
        "src/*:functions": Counts(1, 1),
    }


def test_the_metrics_are_istanbuls_four():
    assert METRICS == ("branches", "functions", "lines", "statements")


def test_every_run_has_a_committed_floors_file():
    committed = {path.stem for path in coverage_floors.FLOORS_DIR.glob("*.json")}

    assert set(RUNS) <= committed


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Run:
    """A run of tmp_path/web with its floors under tmp_path/floors."""
    floors = tmp_path / "floors"
    floors.mkdir()
    monkeypatch.setattr(coverage_floors_ts, "FLOORS_DIR", floors)
    write_floors(
        floors / "web.json",
        Floors(("src",), {"total:lines": 50, "total:statements": 50}),
    )
    (tmp_path / "web" / "coverage").mkdir(parents=True)
    return Run("web", "coverage")


def write_summary(repo: Path, files: dict[str, dict[str, object]]) -> None:
    """Write tmp_path/web/coverage/coverage-summary.json."""
    workspace = repo / "web"
    report = {f"{workspace}/{path}": value for path, value in files.items()}
    (workspace / "coverage" / "coverage-summary.json").write_text(
        json.dumps(report), encoding="utf-8"
    )


def floors_of(repo: Path) -> dict[str, object]:
    """The floors file of the run fixture."""
    data = json.loads((repo / "floors" / "web.json").read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_a_run_matching_its_floors_passes(tmp_path: Path, run: Run):
    write_summary(tmp_path, {"main.ts": entry((50, 100), (51, 100))})

    assert check_run("web", run, update=False, repo=tmp_path) == []


def test_a_run_below_or_far_above_its_floors_fails(tmp_path: Path, run: Run):
    write_summary(tmp_path, {"main.ts": entry((49, 100), (52, 100))})

    assert check_run("web", run, update=False, repo=tmp_path) == [
        "total:lines: 49.00% is below its floor 50%",
        (
            "total:statements: 52.00% is more than 1 point above its floor 50%, "
            "raise the floor to 52"
        ),
    ]


def test_measured_metrics_without_floors_and_stale_floors_fail(
    tmp_path: Path, run: Run
):
    write_summary(tmp_path, {"src/a.ts": entry((50, 100), (50, 100), (1, 2))})

    assert check_run("web", run, update=False, repo=tmp_path) == [
        "src/*:functions: no floor, add 50 (measured 50.00%)",
        "src/*:lines: no floor, add 50 (measured 50.00%)",
        "src/*:statements: no floor, add 50 (measured 50.00%)",
        "total:functions: no floor, add 50 (measured 50.00%)",
    ]
    write_summary(tmp_path, {"main.ts": entry((0, 0), (50, 100))})

    assert check_run("web", run, update=False, repo=tmp_path) == [
        "total:lines: no measured code, remove its floor"
    ]


def test_update_adds_and_raises_floors_but_never_lowers_one(tmp_path: Path, run: Run):
    write_summary(tmp_path, {"src/a.ts": entry((40, 100), (75, 100), (2, 3))})

    found = check_run("web", run, update=True, repo=tmp_path)

    assert floors_of(tmp_path) == {
        "package_roots": ["src"],
        "floors": {
            "src/*:functions": 66,
            "src/*:lines": 40,
            "src/*:statements": 75,
            "total:functions": 66,
            "total:lines": 50,
            "total:statements": 75,
        },
    }
    assert found == ["total:lines: 40.00% is below its floor 50%"]


def test_a_missing_report_is_a_problem(tmp_path: Path, run: Run):
    found = check_run("web", run, update=False, repo=tmp_path)

    assert found == [
        (
            f"no report at {tmp_path}/web/coverage/coverage-summary.json, "
            "run npm run test:coverage first"
        )
    ]


def test_main_checks_the_named_runs(
    tmp_path: Path,
    run: Run,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    monkeypatch.setattr(coverage_floors_ts, "RUNS", {"web": run})
    monkeypatch.setattr(coverage_floors_ts, "REPO", tmp_path)
    write_summary(tmp_path, {"main.ts": entry((50, 100), (50, 100))})
    passing = coverage_floors_ts.main(["web"])
    write_summary(tmp_path, {"main.ts": entry((10, 100), (50, 100))})
    failing = coverage_floors_ts.main([])

    assert (passing, failing) == (0, 1)
    assert capsys.readouterr().out == (
        "coverage web: 0 problems\n"
        "coverage web total:lines: 10.00% is below its floor 50%\n"
        "coverage web: 1 problems\n"
    )


def test_main_refuses_unknown_runs(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit) as exit_info:
        coverage_floors_ts.main(["nope"])

    assert exit_info.value.code == 2
    assert "unknown runs: nope" in capsys.readouterr().err
