import json

from repo_rules.test_runners_ts import (
    VITEST_VERSION,
    Runner,
    expand_braces,
    jest_collectors,
    js_strings,
    problems,
    runner_globs,
    vitest_excludes,
)

WEBAPP = """export default defineConfig({
  test: {
    ...sharedTest({ measured: ['src/**'] }),
    include: ['src/**/*.{test,spec}.ts', 'test/project/**/*.test.ts'],
  },
})
"""
JEST = """const shared = { coveragePathIgnorePatterns: ["/test/"] };
module.exports = {
  projects: [
    {
      ...shared,
      displayName: "ios",
      testMatch: ["<rootDir>/src/**/*.test.tsx"],
      testPathIgnorePatterns: ["/node_modules/", String.raw`\\.android\\.test\\.tsx$`],
    },
    { displayName: "android", testMatch: ["<rootDir>/src/**/*.android.test.tsx"] },
  ],
};
"""
MOBILE = 'export default { test: { include: ["*.test.ts", "src/**/*.test.ts"] } };\n'
PACKAGE = 'export default packageConfig(import.meta.url, { include: ["test/**/*.{test,spec}.ts"] });\n'
COMPUTER_USE = (
    'export default packageConfig(import.meta.url, { include: ["test/*.test.mjs"] });\n'
)
MANIFEST = '{"scripts": {"test": "python3 -W error -m unittest discover -s test/native && vitest run"}}\n'

CONFIGS = {
    "webapp/vitest.config.ts": WEBAPP,
    "mobile/vitest.config.ts": MOBILE,
    "mobile/jest.config.cjs": JEST,
    "packages/chat-core/vitest.config.ts": PACKAGE,
    "packages/client/vitest.config.ts": PACKAGE,
    "packages/computer-use/vitest.config.ts": COMPUTER_USE,
    "packages/computer-use/package.json": MANIFEST,
    "package-lock.json": json.dumps(
        {"packages": {"node_modules/vitest": {"version": VITEST_VERSION}}}
    ),
}


def test_braces_expand_into_every_alternative():
    assert expand_braces("src/**/*.{test,spec}.{ts,tsx}") == [
        "src/**/*.test.ts",
        "src/**/*.test.tsx",
        "src/**/*.spec.ts",
        "src/**/*.spec.tsx",
    ]
    assert expand_braces("test/*.test.mjs") == ["test/*.test.mjs"]


def test_globs_come_from_every_array_under_the_key():
    assert runner_globs(Runner("webapp/vitest.config.ts", "include"), WEBAPP) == [
        "src/**/*.test.ts",
        "src/**/*.spec.ts",
        "test/project/**/*.test.ts",
    ]
    assert runner_globs(
        Runner("mobile/jest.config.cjs", "testMatch", "<rootDir>/"), JEST
    ) == [
        "src/**/*.test.tsx",
        "src/**/*.android.test.tsx",
    ]


def test_brackets_inside_strings_do_not_end_an_array():
    config = (
        'export default { test: { include: ["src/**/*.[jt]s", "test/*.test.ts"] } }'
    )

    assert runner_globs(Runner("webapp/vitest.config.ts", "include"), config) == [
        "src/**/*.[jt]s",
        "test/*.test.ts",
    ]


def test_jest_projects_keep_their_own_ignore_patterns():
    ios, android = jest_collectors(
        Runner("mobile/jest.config.cjs", "testMatch", "<rootDir>/"), JEST
    )

    assert ios.globs == ("src/**/*.test.tsx",)
    assert ios.ignored == ("/node_modules/", r"\.android\.test\.tsx$")
    assert ios.dropped_by("mobile", "src/ui/A.android.test.tsx") == (
        r"\.android\.test\.tsx$"
    )
    assert android.ignored == ("/node_modules/", "/__rsc_tests__/")
    assert android.collects("mobile", "src/ui/A.android.test.tsx")


def test_ignore_arrays_outside_a_project_apply_to_every_project():
    config = """const shared = { modulePathIgnorePatterns: ["<rootDir>/src/old/"] };
module.exports = { projects: [{ ...shared, testMatch: ["<rootDir>/src/**/*.test.tsx"] }] };
"""

    (project,) = jest_collectors(
        Runner("mobile/jest.config.cjs", "testMatch", "<rootDir>/"), config
    )

    assert project.dropped_by("mobile", "src/old/A.test.tsx") == "<rootDir>/src/old/"
    assert project.collects("mobile", "src/new/A.test.tsx")


def test_an_exclude_of_the_shared_vitest_settings_applies_to_every_config():
    texts = {
        **CONFIGS,
        "vitest.shared.ts": "export const test = { exclude: ['**/slow/**'] };\n",
        "packages/client/test/slow/api.test.ts": "",
    }

    assert problems(texts) == [
        (
            "packages/client/test/slow/api.test.ts: no test runner of packages/client "
            "collects it (`**/slow/**` excludes it)"
        )
    ]


def test_vitest_drops_its_default_exclude_and_the_config_s_own():
    excludes = vitest_excludes(
        "export default { test: { exclude: ['**/archive/**'] } }"
    )

    assert excludes == ["**/node_modules/**", "**/.git/**", "**/archive/**"]


def test_coverage_neither_collects_nor_excludes_tests():
    config = """export default { test: {
      coverage: { include: ['hidden/**'], exclude: ['**/*.test.ts'] },
      include: ['src/**/*.test.ts'], exclude: ['src/retired/**']
    } }"""
    texts = {
        **CONFIGS,
        "webapp/vitest.config.ts": config,
        "webapp/src/index.test.ts": "",
        "webapp/src/retired/index.test.ts": "",
        "webapp/hidden/index.test.ts": "",
    }
    errors = problems(texts)
    assert len(errors) == 2
    assert errors[0].startswith("webapp/hidden/index.test.ts:")
    assert errors[1].startswith("webapp/src/retired/index.test.ts:")
    assert "`src/retired/**` excludes it" in errors[1]


def test_javascript_strings_are_read_with_their_escapes():
    source = """["/node_modules/", "/testUtils\\\\.", String.raw`\\.fixtures\\.tsx?$`, 'a\\'b']"""

    assert js_strings(source) == [
        "/node_modules/",
        r"/testUtils\.",
        r"\.fixtures\.tsx?$",
        "a'b",
    ]


def test_a_test_an_exclusion_drops_fails_with_the_exclusion():
    texts = {
        **CONFIGS,
        "mobile/eslint.config.test.ts": "",
        "webapp/src/dist/format.test.ts": "",
        "webapp/src/node_modules/format.test.ts": "",
        "mobile/src/ui/__rsc_tests__/Button.android.test.tsx": "",
    }

    assert problems(texts) == [
        (
            "mobile/src/ui/__rsc_tests__/Button.android.test.tsx: no test runner of "
            "mobile collects it (`\\.android\\.test\\.tsx$` excludes it; "
            "`/__rsc_tests__/` excludes it)"
        ),
        (
            "webapp/src/node_modules/format.test.ts: no test runner of webapp collects it "
            "(`**/node_modules/**` excludes it)"
        ),
    ]


def test_another_locked_vitest_fails_until_its_defaults_are_copied():
    texts = {
        **CONFIGS,
        "package-lock.json": json.dumps(
            {"packages": {"node_modules/vitest": {"version": "4.0.0"}}}
        ),
    }

    assert problems(texts) == [
        (
            "package-lock.json: vitest is 4.0.0, VITEST_DEFAULT_EXCLUDE is Vitest "
            f"{VITEST_VERSION}'s; copy the new defaultExclude and update both"
        )
    ]


def test_tests_a_runner_collects_pass():
    texts = {
        **CONFIGS,
        "webapp/src/lib/format.test.ts": "",
        "webapp/test/project/favicon.test.ts": "",
        "mobile/app.config.test.ts": "",
        "mobile/src/ui/Button.test.tsx": "",
        "mobile/src/ui/Button.android.test.tsx": "",
        "packages/client/test/api.test.ts": "",
        "packages/computer-use/test/api.test.mjs": "",
        "packages/computer-use/test/native/test_driver.py": "",
        "mobile/modules/push/android/src/test/kotlin/a/PushTest.kt": "",
    }

    assert problems(texts) == []


def test_a_test_no_runner_collects_fails():
    texts = {
        **CONFIGS,
        "webapp/src/lib/format.test.mjs": "",
        "webapp/src/lib/Button.test.tsx": "",
        "mobile/src/platform/storage.test.mjs": "",
        "mobile/test/project/variants.test.tsx": "",
        "packages/client/test/api.test.mjs": "",
        "packages/computer-use/test/nested/api.test.mjs": "",
        "packages/computer-use/test/native/nested/test_driver.py": "",
    }

    found = problems(texts)

    assert [item.split(":")[0] for item in found] == sorted(
        path for path in texts if path not in CONFIGS
    )
    assert "no test runner of webapp collects it" in found[-1]


def test_a_runner_whose_globs_cannot_be_read_fails():
    texts = {
        **CONFIGS,
        "webapp/vitest.config.ts": "export default defineConfig({ test: {} })\n",
        "packages/computer-use/package.json": '{"scripts": {"test": "vitest run"}}\n',
        "mobile/jest.config.cjs": JEST.replace("/node_modules/", "/(node_modules/"),
    }
    del texts["packages/client/vitest.config.ts"]

    assert problems(texts) == [
        (
            "webapp/vitest.config.ts: cannot read its test globs (`include: [...]`) "
            "and exclusions"
        ),
        (
            "mobile/jest.config.cjs: cannot read its test globs (`testMatch: [...]`) "
            "and exclusions"
        ),
        (
            "packages/client/vitest.config.ts: cannot read its test globs "
            "(`include: [...]`) and exclusions"
        ),
        (
            "packages/computer-use/package.json: cannot read the command "
            "`unittest discover -s test/native`"
        ),
    ]
