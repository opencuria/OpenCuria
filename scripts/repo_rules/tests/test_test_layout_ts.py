from repo_rules.test_layout_ts import (
    Elsewhere,
    Entry,
    entry_problems,
    expected_test,
    forward_problems,
    is_helper,
    missing_tests,
    module_keys,
)

LOGIC = "export function run(value: string) {\n  return value.trim();\n}\n"
TYPES = "export interface Shape {\n  name: string;\n}\n"


def test_a_colocated_test_that_imports_its_module_passes():
    texts = {
        "webapp/src/lib/format.ts": LOGIC,
        "webapp/src/lib/format.test.ts": "import { run } from './format'\n",
        "webapp/src/lib/format.dates.test.ts": "import { run } from '@/lib/format'\n",
    }

    assert forward_problems(texts) == []


def test_a_test_named_after_no_module_fails():
    texts = {
        "webapp/src/lib/format.ts": LOGIC,
        "webapp/src/lib/formatting.test.ts": "import { run } from './format'\n",
    }

    assert forward_problems(texts) == [
        (
            "webapp/src/lib/formatting.test.ts: no module 'formatting' in webapp/src/lib/; "
            "name a test <Module>[.<aspect>].test.<ext> after the module it tests"
        )
    ]


def test_a_test_that_does_not_import_the_module_it_is_named_after_fails():
    texts = {
        "webapp/src/lib/gitGraph.ts": LOGIC,
        "webapp/src/lib/gitGraph.test.ts": (
            "import { layout } from '@opencuria/chat-core/gitGraph'\n"
        ),
        "packages/chat-core/src/gitGraph.ts": LOGIC,
    }

    assert forward_problems(texts) == [
        (
            "webapp/src/lib/gitGraph.test.ts: does not import webapp/src/lib/gitGraph, "
            "the module it is named after"
        )
    ]


def test_platform_variants_folder_indexes_and_vue_files_are_modules():
    texts = {
        "mobile/src/ui/Drawer.android.tsx": LOGIC,
        "mobile/src/ui/Drawer.test.tsx": 'import { Drawer } from "./Drawer";\n',
        "webapp/src/stores/harness/index.ts": LOGIC,
        "webapp/src/stores/harness.read.test.ts": "import { use } from '@/stores/harness'\n",
        "webapp/src/components/Card.vue": "<template><div /></template>\n",
        "webapp/src/components/Card.test.ts": "import Card from './Card.vue'\n",
    }

    assert forward_problems(texts) == []


def test_a_platform_variant_test_imports_its_module_by_the_platform_free_name():
    # The Android Jest project resolves "./Drawer" to Drawer.android.tsx and
    # the iOS one "./Sheet" to Sheet.ios.tsx; each test covers its module.
    texts = {
        "mobile/src/ui/Drawer.tsx": LOGIC,
        "mobile/src/ui/Drawer.android.tsx": LOGIC,
        "mobile/src/ui/Drawer.android.test.tsx": 'import { Drawer } from "./Drawer";\n',
        "mobile/src/ui/Sheet.tsx": LOGIC,
        "mobile/src/ui/Sheet.ios.tsx": LOGIC,
        "mobile/src/ui/Sheet.ios.test.tsx": 'import { Sheet } from "./Sheet";\n',
        "mobile/src/ui/Menu.tsx": LOGIC,
        "mobile/src/ui/Menu.android.test.tsx": 'import { run } from "./Other";\n',
    }

    assert forward_problems(texts) == [
        (
            "mobile/src/ui/Menu.android.test.tsx: does not import mobile/src/ui/Menu, "
            "the module it is named after"
        )
    ]
    assert missing_tests(texts, ()) == []


def test_a_test_may_reach_its_module_through_a_helper_or_a_folder_index():
    texts = {
        "webapp/src/components/ui/dialog/DialogContent.vue": "<template />\n",
        "webapp/src/components/ui/dialog/index.ts": (
            "export { default as DialogContent } from './DialogContent.vue'\n"
        ),
        "webapp/src/components/ui/dialog/DialogContent.test.ts": (
            "import { DialogContent } from './index'\n"
        ),
        "mobile/src/settings/Page.tsx": LOGIC,
        "mobile/src/settings/Page.fixtures.ts": 'import { Page } from "./Page";\n',
        "mobile/src/settings/Page.test.tsx": 'import { mount } from "./Page.fixtures";\n',
    }

    assert forward_problems(texts) == []


def test_a_test_may_read_its_module_as_a_file():
    texts = {
        "mobile/src/ui/icons.tsx": LOGIC,
        "mobile/src/ui/icons.test.tsx": (
            'const source = read(path.join(__dirname, "icons.tsx"));\n'
        ),
    }

    assert forward_problems(texts) == []


def test_package_tests_mirror_src_under_test():
    texts = {
        "packages/client/src/types/runners.ts": LOGIC,
        "packages/client/test/types/runners.test.ts": (
            'import { x } from "../../src/types/runners";\n'
        ),
        "packages/client/src/files.ts": LOGIC,
        "packages/client/src/files.test.ts": 'import { x } from "./files";\n',
    }

    assert forward_problems(texts) == [
        (
            "packages/client/src/files.test.ts: tests of packages/client live under "
            "packages/client/test/, mirroring src/"
        )
    ]


def test_a_built_entry_point_counts_as_its_source():
    texts = {
        "packages/computer-use/src/server.ts": LOGIC,
        "packages/computer-use/test/testUtils.mjs": (
            'export const SERVER = new URL("../dist/server.js", import.meta.url);\n'
        ),
        "packages/computer-use/test/server.browser.test.mjs": (
            'import { SERVER } from "./testUtils.mjs";\n'
        ),
    }

    assert forward_problems(texts) == []


def test_whole_workspace_tests_live_only_in_test_project():
    texts = {
        "mobile/test/project/platformVariants.test.ts": "import fs from 'node:fs'\n",
        "packages/chat-core/test/project/clientBoundaries.test.ts": "x\n",
        "mobile/test/variants.test.ts": "x\n",
    }

    assert forward_problems(texts) == [
        (
            "mobile/test/variants.test.ts: tests live next to their module; tests of the "
            "whole workspace in mobile/test/project/"
        )
    ]


def test_test_code_in_a_test_folder_needs_a_helper_name():
    texts = {
        "packages/client/test/support.ts": "export const x = 1;\n",
        "packages/client/test/testUtils.ts": "export const y = 1;\n",
        "webapp/test/setup.ts": "x\n",
    }

    assert forward_problems(texts) == [
        (
            "packages/client/test/support.ts: test code in test/ is a test file or a named "
            "helper (*.fixtures.ts, testUtils.*, setup.*, *_fixtures.py)"
        )
    ]


def test_spec_files_are_not_a_test_naming():
    texts = {"webapp/src/a.ts": LOGIC, "webapp/src/a.spec.ts": "import './a'\n"}

    assert forward_problems(texts) == [
        "webapp/src/a.spec.ts: name tests <Module>[.<aspect>].test.<ext>, not .spec"
    ]


def test_kotlin_tests_mirror_their_package_and_class():
    main = "mobile/modules/push/android/src/main/java/expo/modules/push"
    test = "mobile/modules/push/android/src/test/java/expo/modules/push"
    texts = {
        f"{main}/Decryptor.kt": "package expo.modules.push\n",
        f"{test}/DecryptorTest.kt": "package expo.modules.push\n",
        f"{test}/DecryptorPaddingTest.kt": "package expo.modules.push\n",
        f"{test}/RelayTest.kt": "package expo.modules.push\n",
        f"{test}/DecryptorChecks.kt": "package expo.modules.push\n",
        f"{test}/Decryptor2Test.kt": "package expo.modules.other\n",
    }

    assert forward_problems(texts) == [
        f"{test}/Decryptor2Test.kt: declare package expo.modules.push",
        f"{test}/Decryptor2Test.kt: no class Decryptor2 in {main}/",
        f"{test}/DecryptorChecks.kt: name a unit test <Class>Test",
        f"{test}/RelayTest.kt: no class Relay in {main}/",
    ]


def test_python_driver_tests_mirror_the_package_folder():
    texts = {
        "packages/computer-use/native/input_events.py": "def f():\n    return g()\n",
        "packages/computer-use/test/native/test_input_events.py": "x = 1\n",
        "packages/computer-use/test/native/test_input_events_keys.py": "x = 1\n",
        "packages/computer-use/test/native/test_mouse.py": "x = 1\n",
        "packages/computer-use/test/native/driver_fixtures.py": "x = 1\n",
    }

    assert forward_problems(texts) == [
        (
            "packages/computer-use/test/native/test_mouse.py: no module mouse.py in "
            "packages/computer-use/native/"
        )
    ]


def test_helpers_have_the_allowed_names():
    assert is_helper("webapp/src/components/chat/HarnessChatInput.fixtures.ts")
    assert is_helper("mobile/src/ui/rows.fixtures.tsx")
    assert is_helper("mobile/src/settings/testUtils.tsx")
    assert is_helper("mobile/src/platform/test-mocks/expo-crypto.ts")
    assert is_helper("webapp/test/setup.ts")
    assert is_helper("mobile/test/native-ui/controls.cjs")
    assert not is_helper("packages/client/test/support.ts")
    assert not is_helper("webapp/src/lib/helpers.ts")


def test_module_keys_join_variants_and_folder_indexes():
    assert module_keys("mobile/src/ui/Drawer.android.tsx") == (
        ("mobile/src/ui", "Drawer"),
    )
    assert module_keys("webapp/src/stores/harness/index.ts") == (
        ("webapp/src/stores/harness", "index"),
        ("webapp/src/stores", "harness"),
    )
    assert module_keys("packages/computer-use/native/tree.py") == (
        ("packages/computer-use/native", "tree"),
    )


def test_modules_with_logic_and_no_test_are_missing():
    texts = {
        "webapp/src/lib/format.ts": LOGIC,
        "webapp/src/lib/format.test.ts": "import './format'\n",
        "webapp/src/lib/parse.ts": LOGIC,
        "webapp/src/lib/shapes.ts": TYPES,
        "webapp/src/lib/shapes.d.ts": LOGIC,
        "packages/chat-core/src/git.ts": LOGIC,
        "packages/chat-core/src/generated/openapi.ts": LOGIC,
        "packages/computer-use/native/tree.py": "def f():\n    return g()\n",
        "packages/computer-use/native/consts.py": "def f():\n    return 1\n",
    }

    missing = missing_tests(texts, ())

    assert [str(item) for item in missing] == [
        (
            "packages/chat-core/src/git.ts: logic without a test; expected "
            "packages/chat-core/test/git[.<aspect>].test.ts"
        ),
        (
            "packages/computer-use/native/tree.py: logic without a test; expected "
            "packages/computer-use/test/native/test_tree[_<aspect>].py"
        ),
        (
            "webapp/src/lib/parse.ts: logic without a test; expected "
            "webapp/src/lib/parse[.<aspect>].test.ts(x)"
        ),
    ]
    assert [item.area for item in missing] == [
        "packages/chat-core/src",
        "packages/computer-use/native",
        "webapp/src/lib",
    ]


def test_platform_variants_are_one_module_with_one_test():
    texts = {
        "mobile/src/ui/Drawer.tsx": LOGIC,
        "mobile/src/ui/Drawer.android.tsx": LOGIC,
        "mobile/src/ui/Sheet.tsx": LOGIC,
        "mobile/src/ui/Sheet.ios.tsx": LOGIC,
        "mobile/src/ui/Sheet.test.tsx": 'import { Sheet } from "./Sheet";\n',
    }

    missing = missing_tests(texts, ())

    assert [(item.path, item.variants) for item in missing] == [
        ("mobile/src/ui/Drawer.tsx", ("mobile/src/ui/Drawer.android.tsx",))
    ]


def test_kotlin_sources_need_their_unit_test_unless_excused():
    main = "mobile/modules/push/android/src/main/java/expo/modules/push"
    expo = "package expo.modules.push\nimport expo.modules.kotlin.modules.Module\n"
    texts = {
        f"{main}/Decryptor.kt": "package expo.modules.push\n",
        f"{main}/Module.kt": expo,
        f"{main.replace('main', 'test')}/DecryptorTest.kt": "package expo.modules.push\n",
    }
    untested = (Entry(f"{main}/Module.kt", "Expo module glue.", "native"),)

    assert missing_tests(texts, untested) == []


def test_a_native_entry_excuses_no_plain_kotlin_class():
    main = "mobile/modules/push/android/src/main/java/expo/modules/push"
    texts = {
        f"{main}/Module.kt": "package expo.modules.push\nimport android.os.Bundle\n",
        f"{main}/Bridge.kt": "package expo.modules.push\nexternal fun start(): Long\n",
        f"{main}/Padding.kt": "package expo.modules.push\nclass Padding\n",
    }
    untested = (Entry(f"{main}/**", "Expo module of the push extension.", "native"),)

    assert [str(missing) for missing in missing_tests(texts, untested)] == [
        (
            f"{main}/Padding.kt: logic without a test; expected "
            f"{main.replace('main', 'test')}/PaddingTest.kt"
        )
    ]
    assert expected_test(f"{main}/Module.kt") == (
        f"{main.replace('main', 'test')}/ModuleTest.kt"
    )


def test_an_untested_entry_needs_a_known_kind_a_reason_and_an_excused_file():
    texts = {
        "mobile/app.config.ts": LOGIC,
        "mobile/metro.config.cjs": "module.exports = {};\n",
        "webapp/src/lib/format.ts": LOGIC,
        "webapp/src/lib/format.test.ts": "import './format'\n",
    }
    untested = (
        Entry("mobile/app.config.ts", "Expo app config.", "config"),
        Entry("mobile/metro.config.cjs", "Metro config.", "config"),
        Entry("webapp/src/lib/format.ts", "Tested anyway.", "config"),
        Entry("mobile/app.config.ts", "", "big"),
    )

    assert entry_problems(texts, (), untested, ()) == [
        (
            "mobile/metro.config.cjs: stale untested entry, every file it matches has a "
            "test or no logic"
        ),
        (
            "webapp/src/lib/format.ts: stale untested entry, every file it matches has a "
            "test or no logic"
        ),
        (
            "mobile/app.config.ts: unknown kind 'big'; allowed are config, "
            "declarative, native, route"
        ),
        "mobile/app.config.ts: an untested entry needs a reason",
    ]


def test_a_declarative_entry_excuses_only_modules_that_do_not_branch():
    values = (
        "export function colors(theme: Theme) {\n  return { ink: theme.text };\n}\n"
    )
    branching = "export function tone(busy: boolean) {\n  return busy ? 'a' : 'b';\n}\n"
    texts = {"mobile/src/ui/field.ts": values, "mobile/src/ui/tone.ts": branching}
    untested = (
        Entry("mobile/src/ui/field.ts", "Design values.", "declarative"),
        Entry("mobile/src/ui/tone.ts", "Design values.", "declarative"),
    )

    assert missing_tests(texts, untested) == []
    assert entry_problems(texts, (), untested, ()) == [
        (
            "mobile/src/ui/tone.ts: a declarative entry excuses a module that branches "
            "or loops; it needs a test"
        )
    ]


def test_a_helper_entry_that_matches_no_file_is_stale():
    helpers = (Entry("**/*.fixtures.ts", "fakes"), Entry("**/gone/**", "nothing"))

    assert entry_problems({"webapp/src/a.fixtures.ts": "x"}, helpers, (), ()) == [
        "**/gone/**: stale helper entry, it matches no tracked file"
    ]


def test_a_test_that_cannot_lie_next_to_its_module_is_listed_with_it():
    module = "mobile/modules/runtime/inspector/app-inspector.js"
    texts = {
        module: LOGIC,
        "mobile/src/apps/app-inspector.test.ts": (
            'read(new URL("../../modules/runtime/inspector/app-inspector.js"));\n'
        ),
    }
    moved = (Elsewhere("mobile/src/apps/app-inspector.test.ts", module, "asset dir"),)

    assert forward_problems(texts, moved) == []
    assert missing_tests(texts, (), moved) == []
    assert forward_problems(texts, ()) == [
        (
            "mobile/src/apps/app-inspector.test.ts: no module 'app-inspector' in "
            "mobile/src/apps/; name a test <Module>[.<aspect>].test.<ext> after the "
            "module it tests"
        )
    ]


def test_an_elsewhere_entry_needs_a_reason_its_test_and_its_module():
    moved = (Elsewhere("mobile/src/a.test.ts", "mobile/src/gone.ts", ""),)

    assert entry_problems({"mobile/src/b.ts": LOGIC}, (), (), moved) == [
        "mobile/src/a.test.ts: a test placed elsewhere needs a reason",
        "mobile/src/a.test.ts: stale elsewhere entry, no such test file",
        "mobile/src/a.test.ts: its module mobile/src/gone.ts does not exist",
    ]


def test_a_test_may_load_its_module_by_path():
    texts = {
        "mobile/plugins/withVersions.js": LOGIC,
        "mobile/plugins/withVersions.test.ts": (
            'const p = pluginModule("./withVersions.js");\n'
        ),
    }

    assert forward_problems(texts) == []


def test_a_bare_module_name_is_no_reference():
    texts = {
        "mobile/plugins/withVersions.js": LOGIC,
        "mobile/plugins/withVersions.test.ts": 'describe("withVersions", run);\n',
    }

    assert forward_problems(texts) == [
        (
            "mobile/plugins/withVersions.test.ts: does not import "
            "mobile/plugins/withVersions, the module it is named after"
        )
    ]


def test_a_kotlin_aspect_test_covers_its_class():
    main = "mobile/modules/push/android/src/main/java/expo/modules/push"
    test = main.replace("main", "test")
    texts = {
        f"{main}/Decryptor.kt": "package expo.modules.push\n",
        f"{test}/DecryptorPaddingTest.kt": "package expo.modules.push\n",
    }

    assert missing_tests(texts, ()) == []


def test_a_python_script_with_top_level_logic_has_logic():
    script = "import json\nfor name in json.loads('[]'):\n    print(name)\n"
    constants = '"""Doc."""\nVERSION = "1"\n'
    texts = {
        "packages/cua/pack.py": script,
        "packages/cua/version.py": constants,
    }

    assert [missing.path for missing in missing_tests(texts, ())] == [
        "packages/cua/pack.py"
    ]
