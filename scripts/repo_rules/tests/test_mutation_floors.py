import json
from pathlib import Path

import pytest

from repo_rules import mutation_floors
from repo_rules.mutation_floors import (
    Equivalent,
    Run,
    Score,
    equivalent_problems,
    floor_problems,
    load_equivalents,
    load_floors,
    load_run,
    mutation_of,
    run_problems,
    scores,
    survivors,
    updated,
    write_floors,
)

#: A mutated module as mutmut writes it: the original and two mutants.
SOURCE = """\
import os


def x_limit__mutmut_orig(value):
    return min(value, 10)


def x_limit__mutmut_1(value):
    return min(value, 11)


def x_limit__mutmut_2(value):
    return max(value, 10)
"""
SPANS = {
    "x_limit__mutmut_orig": [2, 5],
    "x_limit__mutmut_1": [6, 9],
    "x_limit__mutmut_2": [10, 13],
}
ONE = "pkg.mod.x_limit__mutmut_1"
TWO = "pkg.mod.x_limit__mutmut_2"
ELEVEN = ("- return min(value, 10)", "+ return min(value, 11)")
SAME = Equivalent(ELEVEN, "the limit is never reached")


def write_mutants(
    root: Path, codes: dict[str, object], module: str = "pkg/mod.py"
) -> Path:
    """Write mutmut's files for *module* below ``root/mutants``."""
    mutants = root / "mutants"
    path = mutants / module
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(SOURCE, encoding="utf-8")
    meta = {"exit_code_by_key": codes, "hash_by_function_name": {}}
    Path(f"{path}.meta").write_text(json.dumps(meta), encoding="utf-8")
    spans = {"version": 1, "spans": SPANS}
    Path(f"{path}.spans").write_text(json.dumps(spans), encoding="utf-8")
    return mutants


def write_source(
    project: Path, source: str = "def limit(value):\n    return min(value, 10)\n"
) -> None:
    """Write the original module the mutants of ``write_mutants`` come from."""
    path = project / "pkg" / "mod.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")


def write_equivalents(root: Path, entries: dict[str, object]) -> Path:
    path = root / mutation_floors.EQUIVALENTS_FILE
    path.write_text(json.dumps(entries), encoding="utf-8")
    return path


def test_load_run_reads_every_mutated_module(tmp_path):
    mutants = write_mutants(tmp_path, {ONE: 1, TWO: None})
    write_mutants(tmp_path, {"pkg.sub.x_f__mutmut_1": 0}, module="pkg/sub.py")
    (mutants / "pkg" / "plain.py").write_text("x = 1\n", encoding="utf-8")

    run = load_run(mutants)

    assert run.codes == {
        "pkg/mod.py": {ONE: 1, TWO: None},
        "pkg/sub.py": {"pkg.sub.x_f__mutmut_1": 0},
    }
    assert run.module_of("pkg.sub.x_f__mutmut_1") == "pkg/sub.py"
    assert run.module_of("pkg.sub.x_g__mutmut_1") is None


@pytest.mark.parametrize("code", [True, "1", 1.0])
def test_load_run_refuses_exit_codes_that_are_not_integers(tmp_path, code):
    mutants = write_mutants(tmp_path, {ONE: code})

    with pytest.raises(TypeError, match="exit code must be an integer or null"):
        load_run(mutants)


def test_mutation_of_names_the_changed_lines(tmp_path):
    mutants = write_mutants(tmp_path, {ONE: 0, TWO: 0})

    assert mutation_of(mutants, "pkg/mod.py", ONE) == ELEVEN
    assert mutation_of(mutants, "pkg/mod.py", TWO) == (
        "- return min(value, 10)",
        "+ return max(value, 10)",
    )


def test_mutation_of_refuses_unknown_span_formats(tmp_path):
    mutants = write_mutants(tmp_path, {ONE: 0})
    spans = mutants / "pkg" / "mod.py.spans"
    spans.write_text(json.dumps({"version": 2, "spans": SPANS}), encoding="utf-8")

    with pytest.raises(ValueError, match="unknown format, expected version 1"):
        mutation_of(mutants, "pkg/mod.py", ONE)


@pytest.mark.parametrize("span", [None, [6], [6, "9"], [6, 9, 10]])
def test_mutation_of_needs_the_span_of_both_functions(tmp_path, span):
    mutants = write_mutants(tmp_path, {ONE: 0})
    spans = {**SPANS, "x_limit__mutmut_1": span}
    path = mutants / "pkg" / "mod.py.spans"
    path.write_text(json.dumps({"version": 1, "spans": spans}), encoding="utf-8")

    with pytest.raises(KeyError, match="no line span for x_limit__mutmut_1"):
        mutation_of(mutants, "pkg/mod.py", ONE)


def test_scores_count_killed_timed_out_and_type_checked_mutants_as_killed():
    codes: dict[str, int | None] = {
        "m.k1": 1,
        "m.k3": 3,
        "m.timeout": 36,
        "m.cpu": -24,
        "m.typed": 37,
        "m.survived": 0,
        "m.no_tests": 33,
        "m.suspicious": 35,
        "m.segfault": -11,
        "m.skipped": 34,
        "m.equivalent": 0,
    }
    run = Run({"m.py": codes, "n.py": {"n.skipped": 34}})

    measured = scores(run, {"m.equivalent": SAME})

    assert measured == {"m.py": Score(5, 9), "total": Score(5, 9)}
    assert survivors(run, {"m.equivalent": SAME}) == [
        "m.no_tests",
        "m.segfault",
        "m.survived",
        "m.suspicious",
    ]


def test_scores_add_up_modules_to_the_total():
    run = Run({"a.py": {"a.1": 1, "a.2": 0}, "b.py": {"b.1": 1}})

    assert scores(run, {}) == {
        "a.py": Score(1, 2),
        "b.py": Score(1, 1),
        "total": Score(2, 3),
    }


def test_unfinished_mutants_are_problems():
    run = Run({"a.py": {"a.1": None, "a.2": 2, "a.3": 1}})

    assert run_problems(run) == [
        "a.1: not checked, the run did not finish",
        "a.2: not checked, the run did not finish",
    ]
    assert survivors(run, {}) == []


def test_load_equivalents_reads_mutations_and_reasons(tmp_path):
    path = write_equivalents(
        tmp_path, {ONE: {"mutation": list(ELEVEN), "reason": SAME.reason}}
    )

    assert load_equivalents(path) == {ONE: SAME}
    assert load_equivalents(tmp_path / "missing.json") == {}


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({"mutation": [], "reason": "r"}, "mutation must list the changed lines"),
        ({"mutation": [1], "reason": "r"}, "mutation must list the changed lines"),
        ({"mutation": "- a", "reason": "r"}, "mutation must list the changed lines"),
        ({"mutation": ["- a"]}, "reason must be one non-empty line"),
        ({"mutation": ["- a"], "reason": " "}, "reason must be one non-empty line"),
        ({"mutation": ["- a"], "reason": "a\nb"}, "reason must be one non-empty line"),
    ],
)
def test_load_equivalents_refuses_incomplete_entries(tmp_path, entry, message):
    path = write_equivalents(tmp_path, {ONE: entry})

    with pytest.raises(TypeError, match=message):
        load_equivalents(path)


def test_equivalents_must_still_describe_a_surviving_mutant(tmp_path):
    mutants = write_mutants(tmp_path, {ONE: 0, TWO: 1})
    run = load_run(mutants)
    gone = "pkg.mod.x_other__mutmut_1"
    equivalents = {
        ONE: SAME,
        TWO: Equivalent(("- return min(value, 10)", "+ return max(value, 10)"), "r"),
        gone: SAME,
    }

    assert equivalent_problems(run, equivalents, mutants) == [
        f"{TWO}: listed as equivalent but killed, remove it",
        f"{gone}: listed as equivalent but no such mutant, remove it",
    ]


def test_equivalents_of_skipped_mutants_are_stale(tmp_path):
    mutants = write_mutants(tmp_path, {ONE: 34})

    assert equivalent_problems(load_run(mutants), {ONE: SAME}, mutants) == [
        f"{ONE}: listed as equivalent but killed, remove it"
    ]


@pytest.mark.parametrize("code", [33, 35, -11])
def test_only_a_mutant_whose_tests_ran_and_passed_can_be_equivalent(tmp_path, code):
    mutants = write_mutants(tmp_path, {ONE: code})

    assert equivalent_problems(load_run(mutants), {ONE: SAME}, mutants) == [
        (
            f"{ONE}: listed as equivalent but its tests did not run and pass "
            f"(mutmut exit code {code}); only a survivor can be equivalent"
        )
    ]


def test_an_equivalent_whose_mutant_changed_must_be_checked_again(tmp_path):
    mutants = write_mutants(tmp_path, {ONE: 0, TWO: 0})
    run = load_run(mutants)

    assert equivalent_problems(run, {TWO: SAME}, mutants) == [
        (
            f"{TWO}: listed as equivalent for {list(ELEVEN)} but now mutates "
            "['- return min(value, 10)', '+ return max(value, 10)'], check it again"
        )
    ]
    assert equivalent_problems(run, {ONE: SAME}, mutants) == []


def test_floor_problems_hold_scores_between_their_floor_and_one_point_above():
    measured = {"total": Score(19, 20), "a.py": Score(9, 10), "b.py": Score(10, 10)}
    floors = {"total": 95, "a.py": 89, "b.py": 100}

    assert floor_problems(measured, floors) == []
    assert floor_problems(measured, {**floors, "a.py": 90}) == []
    assert floor_problems(measured, {**floors, "a.py": 91}) == [
        "a.py: score 90.00% is below its floor 91%"
    ]
    assert floor_problems(measured, {**floors, "a.py": 88}) == [
        (
            "a.py: score 90.00% is more than 1 point above its floor 88%, "
            "raise the floor to 90"
        )
    ]


def test_floor_problems_name_missing_and_stale_floors():
    measured = {"total": Score(2, 3)}

    assert floor_problems(measured, {"gone.py": 100}) == [
        "gone.py: no scored mutants, remove its floor",
        "total: no floor, add 66 (score 66.67%)",
    ]


def test_updated_adds_and_raises_floors_but_never_lowers_them():
    measured = {"total": Score(9, 10), "a.py": Score(1, 2), "b.py": Score(3, 3)}

    assert updated(measured, {"total": 95, "a.py": 40, "gone.py": 70}) == {
        "a.py": 50,
        "b.py": 100,
        "total": 95,
    }


def test_floors_round_trip_and_refuse_non_integers(tmp_path):
    path = tmp_path / "floors.json"
    write_floors(path, {"total": 100, "a.py": 97})

    assert load_floors(path) == {"total": 100, "a.py": 97}
    path.write_text(json.dumps({"floors": {"total": 99.5}}), encoding="utf-8")
    with pytest.raises(TypeError, match="every floor must be an integer"):
        load_floors(path)


@pytest.fixture
def floors_dir(tmp_path, monkeypatch):
    directory = tmp_path / "floors"
    directory.mkdir()
    monkeypatch.setattr(mutation_floors, "FLOORS_DIR", directory)
    return directory


def test_main_passes_when_every_survivor_is_documented(tmp_path, floors_dir, capsys):
    project = tmp_path / "project"
    write_source(project)
    write_mutants(project, {ONE: 0, TWO: 1})
    write_equivalents(project, {ONE: {"mutation": list(ELEVEN), "reason": "r"}})
    write_floors(floors_dir / "p.json", {"total": 100, "pkg/mod.py": 100})

    assert mutation_floors.main(["p", str(project)]) == 0
    assert capsys.readouterr().out == (
        "mutation p: score 100.00%, 1 equivalent, 2 groups, 0 problems\n"
    )


def test_main_fails_on_an_undocumented_survivor(tmp_path, floors_dir, capsys):
    project = tmp_path / "project"
    write_source(project)
    write_mutants(project, {ONE: 0, TWO: 1})
    write_floors(floors_dir / "p.json", {"total": 100, "pkg/mod.py": 100})

    assert mutation_floors.main(["p", str(project)]) == 1
    assert capsys.readouterr().out.splitlines() == [
        f"mutation p survivor: {ONE}",
        "mutation p pkg/mod.py: score 50.00% is below its floor 100%",
        "mutation p total: score 50.00% is below its floor 100%",
        "mutation p: score 50.00%, 0 equivalent, 2 groups, 2 problems",
    ]


def test_main_update_writes_missing_floors(tmp_path, floors_dir, capsys):
    project = tmp_path / "project"
    write_source(project)
    write_mutants(project, {ONE: 0, TWO: 1})
    write_floors(floors_dir / "p.json", {})

    assert mutation_floors.main(["p", str(project), "--update"]) == 0
    assert load_floors(floors_dir / "p.json") == {"pkg/mod.py": 50, "total": 50}
    assert capsys.readouterr().out.endswith("2 groups, 0 problems\n")


def test_main_reports_a_run_without_mutants(tmp_path, floors_dir, capsys):
    project = tmp_path / "project"
    (project / "mutants").mkdir(parents=True)
    write_floors(floors_dir / "p.json", {"total": 100})

    assert mutation_floors.main(["p", str(project)]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "mutation p total: no scored mutants, remove its floor",
        "mutation p: no scored mutants, 0 equivalent, 0 groups, 1 problems",
    ]


def test_main_reads_the_results_of_another_mutants_dir(tmp_path, floors_dir, capsys):
    project = tmp_path / "project"
    write_source(project)
    write_mutants(project / "mutants", {ONE: 1, TWO: 1})
    write_floors(floors_dir / "p.json", {"total": 100, "pkg/mod.py": 100})

    arguments = ["p", str(project), "--mutants-dir", "mutants/mutants"]
    assert mutation_floors.main(arguments) == 0
    assert capsys.readouterr().out.endswith("2 groups, 0 problems\n")


def test_main_fails_on_code_mutmut_never_mutated(tmp_path, floors_dir, capsys):
    project = tmp_path / "project"
    write_source(project, "@app.route\ndef limit(value):\n    return min(value, 10)\n")
    write_mutants(project, {ONE: 1, TWO: 1})
    write_floors(floors_dir / "p.json", {"total": 100, "pkg/mod.py": 100})

    assert mutation_floors.main(["p", str(project)]) == 1
    assert capsys.readouterr().out.splitlines() == [
        (
            "mutation p pkg/mod.py:2 limit: mutmut never mutates it "
            "(decorated with @app.route)"
        ),
        "mutation p: score 100.00%, 0 equivalent, 2 groups, 1 problems",
    ]
