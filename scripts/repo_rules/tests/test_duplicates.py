import pytest

from repo_rules.duplicates import (
    NPM_COMMAND,
    TEST_FILES,
    config_problems,
    expected_production,
    expected_tests,
    ignore_markers,
    is_scanned,
    script_problems,
)
from repo_rules.repository import matches

OUT_OF_SCOPE = ["package-lock.json", "backend/common/generated/**"]
# Built from parts so that jscpd does not read this file's own lines as markers.
START = "jscpd:" + "ignore-start"
END = "jscpd:" + "ignore-end"


def production() -> dict[str, object]:
    return expected_production(OUT_OF_SCOPE)


def test_the_spec_configurations_pass():
    assert config_problems(".jscpd.json", production(), production()) == []
    tests = expected_tests(OUT_OF_SCOPE)
    assert config_problems(".jscpd.tests.json", tests, tests) == []


def test_the_runs_use_the_spec_token_minimums_and_fail_on_any_clone():
    for config, tokens in (
        (expected_production(OUT_OF_SCOPE), 50),
        (expected_tests(OUT_OF_SCOPE), 100),
    ):
        assert config["minTokens"] == tokens
        assert config["threshold"] == 0
        assert config["exitCode"] == 1
        assert config["format"] == [
            "python", "typescript", "tsx", "vue", "kotlin", "swift"
        ]  # fmt: skip
        assert config["crossFormats"] == "typescript,tsx"


def test_production_skips_the_out_of_scope_list_and_the_tests():
    assert expected_production(OUT_OF_SCOPE)["ignore"] == [*OUT_OF_SCOPE, *TEST_FILES]
    assert expected_tests(OUT_OF_SCOPE)["ignore"] == OUT_OF_SCOPE


def test_the_test_pattern_selects_exactly_the_test_files():
    pattern = expected_tests(OUT_OF_SCOPE)["pattern"]
    assert isinstance(pattern, str)
    alternatives = pattern.removeprefix("**/{").removesuffix("}").split(",")

    def selected(path: str) -> bool:
        return any(matches(path, "**/" + alternative) for alternative in alternatives)

    for path in (
        "backend/apps/harness/tests/test_services.py",
        "backend/conftest.py",
        "packages/computer-use/test/native/test_tree.py",
        "webapp/src/components/chat/ChatInput.test.ts",
        "mobile/src/screens/MainScreen.drafts.test.tsx",
        "mobile/src/state/chat/chatController.fixtures.ts",
        "mobile/src/platform/test-mocks/expoRouter.ts",
        "mobile/modules/opencuria-push/android/src/test/java/a/RelayTest.kt",
    ):
        assert selected(path), path
        assert any(matches(path, glob) for glob in TEST_FILES), path
    for path in ("backend/apps/harness/services.py", "webapp/src/App.vue"):
        assert not selected(path), path


def test_a_weakened_option_fails():
    config = {**production(), "minTokens": 80, "threshold": 5}

    assert config_problems(".jscpd.json", config, production()) == [
        ".jscpd.json: minTokens must be 50, not 80",
        ".jscpd.json: threshold must be 0, not 5",
    ]


def test_typescript_and_tsx_stay_one_language():
    config = {**production()}
    del config["crossFormats"]

    assert config_problems(".jscpd.json", config, production()) == [
        ".jscpd.json: crossFormats must be 'typescript,tsx', not None"
    ]


def test_an_extra_ignore_fails():
    ignore = [*OUT_OF_SCOPE, *TEST_FILES, "backend/apps/harness/**"]
    config = {**production(), "ignore": ignore}

    problems = config_problems(".jscpd.json", config, production())

    assert len(problems) == 1
    assert problems[0].startswith(".jscpd.json: ignore must be [")


@pytest.mark.parametrize(
    "key", ["ignorePattern", "skipLocal", "skipIsolated", "maxSize", "maxLines"]
)
def test_options_that_hide_clones_fail(key):
    config = {**production(), key: True}

    assert config_problems(".jscpd.json", config, production()) == [
        f".jscpd.json: option {key!r} is not allowed; it can hide clones"
    ]


def test_presentation_options_are_free():
    expected = expected_production(OUT_OF_SCOPE)
    config = {**expected, "reporters": ["json"], "noTips": True, "output": "r"}

    assert config_problems(".jscpd.json", config, expected) == []


def test_the_npm_script_runs_the_clone_gate():
    assert script_problems({"lint:dupes": NPM_COMMAND}) == []
    assert script_problems({"lint:dupes": "jscpd --config .jscpd.json ."}) != []
    assert script_problems({"lint:dupes": f"{NPM_COMMAND} || true"}) != []
    assert script_problems({}) != []


@pytest.mark.parametrize(
    "line",
    [
        f"# {START}",
        f"// {END}",
        f"/* {START} */",
        f"<!-- {START} -->",
    ],
)
def test_ignore_markers_fail(line):
    assert ignore_markers("a.ts", f"x = 1\n{line}\n") == [
        "a.ts:2: jscpd ignore markers are not allowed; extract the shared code instead"
    ]


def test_files_without_markers_pass():
    assert ignore_markers("a.py", "# jscpd finds clones\nx = 1\n") == []


def test_the_marker_check_covers_the_scanned_formats():
    for path in ("a.py", "a.ts", "a.tsx", "a.vue", "a.kt", "a.swift"):
        assert is_scanned(path)
    for path in ("a.json", "a.md", "a.mjs"):
        assert not is_scanned(path)
