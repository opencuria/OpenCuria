from repo_rules.test_runners_ts import Runner, expand_braces, problems, runner_globs

WEBAPP = """export default defineConfig({
  test: {
    ...sharedTest({ measured: ['src/**'] }),
    include: ['src/**/*.{test,spec}.ts', 'test/project/**/*.test.ts'],
  },
})
"""
JEST = """module.exports = {
  projects: [
    { displayName: "ios", testMatch: ["<rootDir>/src/**/*.test.tsx"] },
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
    }
    del texts["packages/client/vitest.config.ts"]

    assert problems(texts) == [
        "webapp/vitest.config.ts: cannot read its test globs (`include: [...]`)",
        "packages/client/vitest.config.ts: cannot read its test globs (`include: [...]`)",
        (
            "packages/computer-use/package.json: cannot read the command "
            "`unittest discover -s test/native`"
        ),
    ]
