"""Apply every repository rule to the files git tracks."""

import dataclasses
import functools
import re

import pytest

from repo_rules import (
    compatibility,
    declaration_files,
    duplicates,
    eslint_owners,
    file_size,
    internal_tags,
    layout_imports,
    prettier_scope,
    ratchets,
    ruff_ignores,
    runner_flags,
    scope,
    secret_safe_logs,
    shipped_runtime,
    stryker_sandbox,
    suppressions,
    test_layout,
    test_layout_ts,
    test_runners_ts,
    tsconfig_strictness,
    unpack_options,
    vulture_ignores,
)
from repo_rules.repository import (
    REPO_ROOT,
    count_lines,
    matches,
    read_text,
    tracked_files,
)
from repo_rules.word_ban import REGISTER, WordBan


@functools.cache
def _texts() -> dict[str, str | None]:
    return {path: read_text(REPO_ROOT / path) for path in tracked_files()}


@functools.cache
def _register() -> compatibility.Register:
    return compatibility.parse_register(
        (REPO_ROOT / REGISTER).read_text(encoding="utf-8")
    )


def _report(problems: list[str]) -> str:
    return "\n" + "\n".join(problems)


def test_globs_match_within_and_across_directories():
    assert matches("backend/apps/a/migrations/0001_initial.py", "**/migrations/*.py")
    assert matches("mobile/modules/x/Vendor/a/b.h", "mobile/modules/*/Vendor/**")
    assert not matches("mobile/modules/x/y/Vendor/b.h", "mobile/modules/*/Vendor/**")
    assert matches("install.sh", "install.sh")
    assert not matches("scripts/install.sh", "install.sh")


def test_line_counts_follow_wc():
    assert count_lines("") == 0
    assert count_lines("a\nb\n") == 2
    assert count_lines("a\nb") == 2


def test_the_out_of_scope_list_is_current():
    problems = scope.scope_problems(_texts())

    assert not problems, _report(problems)


def test_the_typescript_tools_skip_exactly_the_generated_folders():
    problems = scope.typescript_generated_problems(_texts())

    assert not problems, _report(problems)


def test_hand_written_declaration_files_are_listed():
    problems = declaration_files.declaration_problems(_texts())

    assert not problems, _report(problems)


def test_every_tsconfig_keeps_the_strictest_options():
    texts = _texts()

    problems = [
        *tsconfig_strictness.tsconfig_problems(texts),
        *tsconfig_strictness.script_problems(texts),
    ]

    assert not problems, _report(problems)


def test_the_stryker_sandbox_has_every_module_the_vitest_files_import():
    problems = stryker_sandbox.sandbox_problems(_texts())

    assert not problems, _report(problems)


def test_every_ratcheted_allowlist_exists():
    problems = ratchets.missing_allowlists(_texts().get)

    assert not problems, _report(problems)


def test_the_backend_is_tested_on_the_database_installations_run():
    images = {
        path: set(re.findall(r"^ +image: (postgres:\S+)$", text, re.MULTILINE))
        for path, text in _texts().items()
        if text and (path == "compose.yml" or path.startswith(".github/workflows/"))
    }

    assert len(images["compose.yml"]) == 1
    assert images[".github/workflows/ci.yml"] == images["compose.yml"]
    assert images[".github/workflows/mutation.yml"] == images["compose.yml"]


def test_tracked_code_files_stay_within_the_size_budget():
    sizes = {
        path: count_lines(text)
        for path, text in _texts().items()
        if text is not None and file_size.is_code(path)
    }

    problems = file_size.check_sizes(sizes)

    assert not problems, _report(problems)


def test_the_computer_use_runtime_ships_one_version_every_consumer_names():
    problems = shipped_runtime.version_problems(_texts())

    assert not problems, _report(problems)


def test_every_ruff_per_file_ignore_still_suppresses_something():
    config = REPO_ROOT / ruff_ignores.RUFF_CONFIG
    ignores = ruff_ignores.per_file_ignores(config.read_text(encoding="utf-8"))
    findings = ruff_ignores.ruff_findings({c for i in ignores for c in i.codes})
    python = [path for path in _texts() if path.endswith((".py", ".pyi"))]

    problems = ruff_ignores.ignore_problems(ignores, findings, python)

    assert not problems, _report(problems)


def test_the_shared_ruff_configuration_holds_only_what_the_checks_read():
    config = REPO_ROOT / ruff_ignores.RUFF_CONFIG

    text = config.read_text(encoding="utf-8")

    problems = [
        *ruff_ignores.shared_config_problems(text),
        *ruff_ignores.convention_problems(text),
    ]

    assert not problems, _report(problems)


def test_projects_keep_every_ruff_rule_in_the_shared_configuration():
    problems = ruff_ignores.project_problems(_texts())

    assert not problems, _report(problems)


@pytest.mark.parametrize("project", vulture_ignores.PROJECTS)
def test_every_vulture_ignore_still_hides_something(project: str):
    problems = vulture_ignores.project_problems(project)

    assert not problems, _report(problems)


def test_every_eslint_owner_exemption_names_files_that_use_it():
    found = [
        exemption
        for path, text in _texts().items()
        if text is not None and path.endswith(eslint_owners.CONFIG_NAME)
        for exemption in eslint_owners.exemptions(path, text)
    ]

    problems = eslint_owners.exemption_problems(found, _texts())

    assert len(found) >= 6
    assert not problems, _report(problems)


def test_production_ts_modules_keep_no_exports_for_their_tests():
    problems = internal_tags.tag_problems(_texts())

    assert not problems, _report(problems)


def test_backend_logs_exceptions_without_their_text():
    problems = secret_safe_logs.log_problems(_texts())

    assert not problems, _report(problems)


def test_keyword_option_types_document_every_key_and_default():
    problems = unpack_options.option_problems(_texts())

    assert not problems, _report(problems)


def test_what_is_kept_for_older_versions_is_registered_tested_and_due():
    problems = compatibility.problems_of(_register(), _texts())

    assert not problems, _report(problems)


def test_the_next_major_version_would_list_every_place_to_clean_up():
    register = _register()
    trial = dataclasses.replace(register, major=register.major + 1)
    problems = "\n".join(compatibility.problems_of(trial, _texts()))
    due = [e for e in register.entries if e.removed_in == trial.major]

    assert due
    for spot in compatibility.find_spots(_texts()):
        assert (str(spot) in problems) == any(e.name == spot.name for e in due)


def test_tracked_files_use_no_banned_wording():
    ban = WordBan(_register().names)
    for path, text in _texts().items():
        if scope.in_scope(path):
            ban.check(path, text)

    problems = [str(hit) for hit in ban.hits] + ban.allowlist_problems()

    assert not problems, _report(problems)


@pytest.fixture(scope="module")
def found_suppressions() -> list[suppressions.Suppression]:
    return [
        item
        for path, text in _texts().items()
        if text is not None and scope.in_scope(path) and suppressions.is_scanned(path)
        for item in suppressions.scan(path, text)
    ]


def test_every_suppression_is_rule_specific_and_explained(found_suppressions):
    problems = [str(item) for item in found_suppressions if not item.valid]

    assert not problems, _report(problems)


def test_suppressions_match_the_committed_budgets(found_suppressions):
    projects = {
        suppressions.project_of(path)
        for path, text in _texts().items()
        if text is not None and scope.in_scope(path) and suppressions.is_scanned(path)
    }

    problems = suppressions.check_budgets(
        suppressions.count_by_project(found_suppressions),
        suppressions.load_budgets(),
        projects,
    )

    assert not problems, _report(problems)


def test_the_copy_paste_detection_follows_the_spec():
    problems = duplicates.repository_problems()

    assert not problems, _report(problems)


def test_no_scanned_file_hides_code_from_the_copy_paste_detection():
    problems = [
        problem
        for path, text in _texts().items()
        if text is not None and scope.in_scope(path) and duplicates.is_scanned(path)
        for problem in duplicates.ignore_markers(path, text)
    ]

    assert not problems, _report(problems)


def test_every_ts_test_file_tests_the_module_it_is_named_after():
    problems = test_layout_ts.forward_problems(_texts())

    assert not problems, _report(problems)


def test_the_ts_test_layout_lists_are_current():
    problems = test_layout_ts.entry_problems(_texts())

    assert not problems, _report(problems)


def test_prettier_checks_every_script_file_type():
    problems = prettier_scope.problems(_texts()["package.json"] or "")

    assert not problems, _report(problems)


def test_every_ts_test_file_is_collected_by_a_test_runner():
    problems = test_runners_ts.problems(_texts())

    assert not problems, _report(problems)


def test_no_command_hands_a_test_runner_an_argument_that_changes_the_run():
    problems = runner_flags.problems(_texts())

    assert not problems, _report(problems)


def test_every_ts_module_with_logic_has_a_test():
    missing = [str(item) for item in test_layout_ts.missing_tests(_texts())]

    assert not missing, _report(missing)


def test_every_python_test_file_tests_the_module_it_is_named_after():
    problems = test_layout.forward_problems(_texts())

    assert not problems, _report(problems)


def test_every_python_test_imports_the_module_it_is_named_after():
    problems = layout_imports.import_problems(_texts())

    assert not problems, _report(problems)


def test_the_python_test_layout_lists_are_current():
    problems = test_layout.entry_problems(_texts())

    assert not problems, _report(problems)


def test_every_python_module_with_logic_has_a_test():
    missing = [str(item) for item in test_layout.missing_tests(_texts())]

    assert not missing, _report(missing)
