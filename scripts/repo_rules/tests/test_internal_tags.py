from repo_rules.internal_tags import is_production_source, tag_problems

TAGGED = """\
export const kept = 1;

/**
 * A helper.
 * @internal Exported for its tests.
 */
export function helper() {}
"""
ADVICE = (
    "@internal hides an export for tests from knip --production; test through "
    "what production uses or move the code to a module production imports"
)


def test_a_tagged_export_of_a_production_module_fails_with_its_line():
    texts = {
        "webapp/src/lib/a.ts": TAGGED,
        "packages/chat-core/src/b.ts": "/** @internal */\nexport const b = 1;\n",
        "mobile/src/C.tsx": TAGGED,
        "webapp/src/components/D.vue": f"<script setup lang='ts'>\n{TAGGED}</script>\n",
        "eslint.shared.ts": TAGGED,
    }

    assert tag_problems(texts) == [
        f"eslint.shared.ts:5: {ADVICE}",
        f"mobile/src/C.tsx:5: {ADVICE}",
        f"packages/chat-core/src/b.ts:1: {ADVICE}",
        f"webapp/src/components/D.vue:6: {ADVICE}",
        f"webapp/src/lib/a.ts:5: {ADVICE}",
    ]


def test_tests_and_shared_test_code_may_tag_their_exports():
    texts = {
        "webapp/src/lib/a.test.ts": TAGGED,
        "packages/client/src/client.fixtures.ts": TAGGED,
        "mobile/src/settings/testUtils.tsx": TAGGED,
        "mobile/src/platform/test-mocks/expo-file-system.ts": TAGGED,
        "webapp/test/setup.ts": TAGGED,
    }

    assert tag_problems(texts) == []


def test_only_jsdoc_tags_of_script_sources_count():
    texts = {
        "webapp/src/lib/a.ts": "// @internal is a knip tag\nconst s = '@internal';\n",
        "webapp/src/lib/b.ts": "/* @internal */\nexport const b = 1;\n",
        "webapp/README.md": TAGGED,
        "backend/static/c.js": TAGGED,
        "webapp/src/lib/deleted.ts": None,
    }

    assert tag_problems(texts) == []


def test_production_sources_are_workspace_and_root_scripts():
    assert is_production_source("webapp/vite.config.ts")
    assert is_production_source("knip.ts")
    assert is_production_source("packages/computer-use/build.mjs")
    assert not is_production_source("backend/static/c.js")
    assert not is_production_source("mobile/modules/x/Vendor/lib.js")
    assert not is_production_source("packages/chat-core/src/generated/a.ts")
    assert not is_production_source("mobile/src/a.test.tsx")
    assert not is_production_source("mobile/src/a.fixtures.tsx")
