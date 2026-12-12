import json
from pathlib import Path

import pytest

from repo_rules import mutation_floors_ts
from repo_rules.mutation_floors import Equivalent, Score
from repo_rules.mutation_floors_ts import (
    Mutant,
    check_target,
    equivalent_problems,
    load_report,
    mutation_lines,
    run_problems,
    scores,
    survivors,
)

#: A mutated module of packages/client as Stryker's JSON report holds it.
SOURCE = """\
export function limit(value: number): number {
  if (value > 10) {
    return 10;
  }

  return value;
}
"""
FILE = "packages/client/src/limit.ts"

#: Names of the mutants of ``SOURCE`` below.
GREATER = "src/limit.ts:2:7 EqualityOperator: value >= 10"
ALWAYS = "src/limit.ts:2:7 ConditionalExpression: true"
BLOCK = "src/limit.ts:2:19 BlockStatement: {}"
ELEVEN = "src/limit.ts:3:12 ArithmeticOperator: 11"


def mutant(
    mutator: str,
    replacement: str,
    status: str,
    start: tuple[int, int],
    end: tuple[int, int],
) -> dict[str, object]:
    """One mutant of a Stryker report."""
    return {
        "id": f"{mutator}-{start[0]}-{start[1]}",
        "mutatorName": mutator,
        "replacement": replacement,
        "status": status,
        "location": {
            "start": {"line": start[0], "column": start[1]},
            "end": {"line": end[0], "column": end[1]},
        },
    }


def report(statuses: dict[str, str] | None = None) -> dict[str, object]:
    """A report of ``SOURCE`` whose mutants have ``statuses`` (by name)."""
    given = statuses or {}
    mutants = [
        (GREATER, ("EqualityOperator", "value >= 10", (2, 7), (2, 17))),
        (ALWAYS, ("ConditionalExpression", "true", (2, 7), (2, 17))),
        (BLOCK, ("BlockStatement", "{}", (2, 19), (4, 4))),
        (ELEVEN, ("ArithmeticOperator", "11", (3, 12), (3, 14))),
    ]
    return {
        "schemaVersion": "2",
        "thresholds": {"high": 100, "low": 90},
        "files": {
            FILE: {
                "language": "typescript",
                "source": SOURCE,
                "mutants": [
                    mutant(mutator, replacement, given.get(name, "Killed"), start, end)
                    for name, (mutator, replacement, start, end) in mutants
                ],
            }
        },
    }


def write_report(repo: Path, target: str, data: dict[str, object]) -> None:
    path = repo / "reports" / "mutation" / f"{target}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def mutants_of(data: dict[str, object], tmp_path: Path) -> list[Mutant]:
    write_report(tmp_path, "client", data)
    return load_report(tmp_path / "reports/mutation/client.json", "packages/client")


def test_mutation_lines_show_the_changed_lines_without_blank_ones():
    assert mutation_lines(SOURCE, (2, 7), (2, 17), "value >= 10") == (
        "- if (value > 10) {",
        "+ if (value >= 10) {",
    )
    assert mutation_lines(SOURCE, (2, 19), (4, 4), "{}") == (
        "- if (value > 10) {",
        "- return 10;",
        "- }",
        "+ if (value > 10) {}",
    )
    assert mutation_lines("a\n\nb\n", (1, 1), (3, 2), "c\n\nd") == (
        "- a",
        "- b",
        "+ c",
        "+ d",
    )


def test_a_report_names_its_mutants_below_their_workspace(tmp_path: Path):
    mutants = mutants_of(report({ELEVEN: "Survived"}), tmp_path)
    assert [item.name for item in mutants] == [GREATER, ALWAYS, BLOCK, ELEVEN]
    assert mutants[3] == Mutant(
        "src/limit.ts", ELEVEN, "Survived", ("- return 10;", "+ return 11;")
    )


def test_a_report_of_another_workspace_fails(tmp_path: Path):
    write_report(tmp_path, "client", report())
    with pytest.raises(ValueError, match="is not below webapp"):
        load_report(tmp_path / "reports/mutation/client.json", "webapp")


def test_scores_count_killed_and_timeouts_over_scored_mutants(tmp_path: Path):
    statuses = {
        GREATER: "Timeout",
        ALWAYS: "NoCoverage",
        BLOCK: "CompileError",
        ELEVEN: "Survived",
    }
    mutants = mutants_of(report(statuses), tmp_path)
    assert scores(mutants, {}) == {
        "src/limit.ts": Score(1, 3),
        "total": Score(1, 3),
    }
    equivalent = Equivalent(("- return 10;", "+ return 11;"), "reason")
    assert scores(mutants, {ELEVEN: equivalent})["total"] == Score(1, 2)
    assert survivors(mutants, {ELEVEN: equivalent}) == [ALWAYS]


def test_an_unfinished_run_fails(tmp_path: Path):
    mutants = mutants_of(report({ELEVEN: "Pending"}), tmp_path)
    assert run_problems(mutants) == [
        f"{ELEVEN}: status Pending, the run did not finish"
    ]


def test_an_ignored_mutant_fails_and_is_not_scored(tmp_path: Path):
    mutants = mutants_of(report({ELEVEN: "Ignored", ALWAYS: "Survived"}), tmp_path)

    assert run_problems(mutants) == [
        (
            f"{ELEVEN}: Ignored, left out of the score (a disable comment or an "
            "ignorer): remove what ignores it"
        )
    ]
    assert scores(mutants, {})["total"] == Score(2, 3)
    assert survivors(mutants, {}) == [ALWAYS]


def test_equivalents_must_still_name_their_surviving_mutation(tmp_path: Path):
    mutants = mutants_of(report({ELEVEN: "Survived", ALWAYS: "Survived"}), tmp_path)
    eleven = ("- return 10;", "+ return 11;")
    assert equivalent_problems(mutants, {ELEVEN: Equivalent(eleven, "r")}) == []
    assert equivalent_problems(mutants, {GREATER: Equivalent(("- x",), "r")}) == [
        f"{GREATER}: listed as equivalent but Killed, remove it"
    ]
    changed = (
        f"{ALWAYS}: listed as equivalent for {list(eleven)} but now mutates "
        "['- if (value > 10) {', '+ if (true) {'], check it again"
    )
    assert equivalent_problems(mutants, {ALWAYS: Equivalent(eleven, "r")}) == [changed]
    moved = "src/limit.ts:9:12 ArithmeticOperator: 11"
    assert equivalent_problems(mutants, {moved: Equivalent(eleven, "r")}) == [
        f"{moved}: listed as equivalent but no such mutant (it survives as {ELEVEN})"
    ]
    assert equivalent_problems(mutants, {moved: Equivalent(("- y",), "r")}) == [
        f"{moved}: listed as equivalent but no such mutant, remove it"
    ]


def test_a_mutant_no_test_ran_cannot_be_equivalent(tmp_path: Path):
    mutants = mutants_of(report({ELEVEN: "NoCoverage"}), tmp_path)
    eleven = ("- return 10;", "+ return 11;")

    assert equivalent_problems(mutants, {ELEVEN: Equivalent(eleven, "r")}) == [
        (
            f"{ELEVEN}: listed as equivalent but NoCoverage: no test ran it, so "
            "nothing shows it equivalent; cover it"
        )
    ]


def test_a_target_is_held_to_its_floors_and_ratchets_them(tmp_path: Path):
    write_report(tmp_path, "client", report({ELEVEN: "Survived"}))
    floors = tmp_path / "floors"
    floors.mkdir()
    checked = check_target("client", repo=tmp_path, floors_dir=floors, update=False)
    assert checked.survivors == [ELEVEN]
    assert checked.problems == [
        "src/limit.ts: no floor, add 75 (score 75.00%)",
        "total: no floor, add 75 (score 75.00%)",
    ]
    assert checked.summary == "score 75.00%, 0 equivalent, 2 problems"

    checked = check_target("client", repo=tmp_path, floors_dir=floors, update=True)
    assert checked.problems == []
    assert json.loads((floors / "client.json").read_text(encoding="utf-8")) == {
        "floors": {"src/limit.ts": 75, "total": 75}
    }

    equivalents = {
        ELEVEN: {"mutation": ["- return 10;", "+ return 11;"], "reason": "r"}
    }
    workspace = tmp_path / "packages" / "client"
    workspace.mkdir(parents=True)
    (workspace / "mutation-equivalents.json").write_text(
        json.dumps(equivalents), encoding="utf-8"
    )
    checked = check_target("client", repo=tmp_path, floors_dir=floors, update=False)
    assert checked.survivors == []
    above = "score 100.00% is more than 1 point above its floor 75%"
    assert checked.problems == [
        f"src/limit.ts: {above}, raise the floor to 100",
        f"total: {above}, raise the floor to 100",
    ]


def test_main_checks_every_target_and_refuses_unknown_ones(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    floors = tmp_path / "floors"
    floors.mkdir()
    for target in ("client", "webapp", "mobile"):
        workspace = mutation_floors_ts.TARGETS[target]
        data = report()
        files = data["files"]
        assert isinstance(files, dict)
        data["files"] = {f"{workspace}/src/limit.ts": files[FILE]}
        write_report(tmp_path, target, data)
        (floors / f"{target}.json").write_text(
            json.dumps({"floors": {"src/limit.ts": 100, "total": 100}}),
            encoding="utf-8",
        )
    monkeypatch.setattr(mutation_floors_ts, "REPO", tmp_path)
    monkeypatch.setattr(mutation_floors_ts, "FLOORS_DIR", floors)
    assert mutation_floors_ts.main([]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"mutation {target}: score 100.00%, 0 equivalent, 0 problems"
        for target in ("client", "webapp", "mobile")
    ]
    write_report(tmp_path, "webapp", report({ELEVEN: "Survived"}))
    with pytest.raises(ValueError, match="is not below webapp"):
        mutation_floors_ts.main(["webapp"])
    with pytest.raises(SystemExit):
        mutation_floors_ts.main(["backend"])
    assert "unknown targets: backend" in capsys.readouterr().err
