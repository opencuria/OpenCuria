from repo_rules.file_size import SizeException, check_sizes, is_code


def test_code_files_within_the_budget_pass():
    assert check_sizes({"backend/app.py": 800, "webapp/src/App.vue": 12}, ()) == []


def test_an_oversized_code_file_fails():
    problems = check_sizes({"backend/apps/x/tests/test_big.py": 801}, ())

    assert problems == [
        (
            "backend/apps/x/tests/test_big.py: 801 lines, budget 800: split it into "
            "cohesive modules"
        )
    ]


def test_the_budget_covers_every_code_language_and_skips_data():
    for path in ("a.py", "a.ts", "a.tsx", "a.vue", "a.js", "a.mjs", "a.cjs", "a.kt"):
        assert is_code(path)
    for path in ("a.swift", "a.sh", "a.mm", "a.ps1"):
        assert is_code(path)
    for path in ("a.json", "a.md", "a.svg", "package-lock.json", "a.txt"):
        assert not is_code(path)


def test_a_named_exception_allows_an_oversized_file():
    exceptions = (SizeException("install.sh", "installer", "curl | sh installer"),)

    assert check_sizes({"install.sh": 1800}, exceptions) == []


def test_a_migration_exception_allows_generated_migrations():
    path = "backend/apps/runners/migrations/0001_initial.py"
    exceptions = (SizeException(path, "migration", "generated"),)

    assert check_sizes({path: 1500}, exceptions) == []


def test_a_vendored_exception_allows_vendored_code():
    path = "mobile/modules/opencuria-terminal/Vendor/libghostty-vt/include/x.h"
    exceptions = (SizeException("mobile/modules/*/Vendor/**", "vendored", "upstream"),)

    assert check_sizes({path: 5000}, exceptions) == []


def test_a_stale_exception_fails():
    exceptions = (SizeException("install.sh", "installer", "curl | sh installer"),)

    assert check_sizes({"install.sh": 700}, exceptions) == [
        "install.sh: stale exception, no matching file exceeds the budget"
    ]


def test_an_exception_for_an_unknown_file_fails():
    exceptions = (SizeException("gone.sh", "installer", "removed long ago"),)

    assert check_sizes({"install.sh": 10}, exceptions) == [
        "gone.sh: unknown exception, no tracked code file"
    ]


def test_an_exception_kind_the_spec_does_not_name_fails():
    path = "mobile/src/screens/MainScreen.test.tsx"
    exceptions = (SizeException(path, "large test", "many cases"),)

    problems = check_sizes({path: 1442}, exceptions)

    assert problems[0].startswith(f"{path}: unknown exception kind 'large test'")


def test_an_exception_whose_path_does_not_fit_its_kind_fails():
    path = "mobile/src/screens/MainScreen.test.tsx"
    exceptions = (SizeException(path, "migration", "pretends to be generated"),)

    assert check_sizes({path: 1442}, exceptions) == [
        f"{path}: does not fit the exception kind 'migration'"
    ]


def test_an_exception_without_a_reason_fails():
    exceptions = (SizeException("install.sh", "installer", " "),)

    assert check_sizes({"install.sh": 1800}, exceptions) == [
        "install.sh: a size exception needs a reason"
    ]
