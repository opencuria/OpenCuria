from repo_rules.scope import (
    ScopeEntry,
    in_scope,
    scope_problems,
    typescript_generated_problems,
)


def test_generated_and_vendored_files_are_out_of_scope():
    assert not in_scope("package-lock.json")
    assert not in_scope("backend/apps/runners/migrations/0007_workspace_state.py")
    assert not in_scope("mobile/modules/opencuria-terminal/Vendor/libghostty/x.h")
    assert not in_scope("packages/computer-use/third_party/NODE-LICENSE.txt")
    assert not in_scope("contracts/openapi.json")
    assert not in_scope("backend/common/generated/realtime_runner.py")
    assert not in_scope("runner/src/generated/__init__.py")
    assert not in_scope("packages/chat-core/src/generated/realtimeFrontend.ts")


def test_hand_written_files_are_in_scope():
    assert in_scope("backend/apps/runners/models/workspaces.py")
    assert in_scope("backend/apps/runners/migrations/__init__.py")
    assert in_scope("mobile/src/screens/MainScreen.tsx")
    assert in_scope("packages/computer-use/src/server.ts")


def test_drift_tests_next_to_generated_modules_are_hand_written():
    assert in_scope("backend/common/tests/generated/test_realtime_runner.py")
    assert in_scope("runner/tests/generated/test_realtime_runner.py")
    assert in_scope("contracts/realtime/runner.schema.json")


def test_entries_need_a_known_kind_a_reason_and_a_tracked_file():
    entries = (
        ScopeEntry("a/*.gen.ts", "generated", "written by gen.mjs"),
        ScopeEntry("b/**", "handmade", "wrong kind"),
        ScopeEntry("c/**", "vendored", ""),
        ScopeEntry("gone/**", "vendored", "removed"),
    )

    assert scope_problems(["a/x.gen.ts", "b/y.ts", "c/z.ts"], entries) == [
        "b/**: unknown kind 'handmade'",
        "c/**: an out-of-scope entry needs a reason",
        "gone/**: stale entry, it matches no tracked file",
    ]


def test_the_typescript_tools_skip_the_generated_folders_of_the_list():
    entries = "packages/chat-core/src/generated/**"
    texts = {
        "generated.ts": f'export const GENERATED_SOURCES = [\n  "{entries}",\n];\n',
        ".prettierignore": "**/coverage/\npackages/chat-core/src/generated/\n",
        "packages/chat-core/src/generated/realtime.ts": "",
        "backend/common/generated/realtime_runner.py": "",
    }

    assert typescript_generated_problems(texts) == []

    texts[".prettierignore"] = "# generated\n**/generated/**\n"
    texts["generated.ts"] = 'GENERATED_SOURCES = ["**/generated/**"];'
    assert typescript_generated_problems(texts) == [
        f"generated.ts: GENERATED_SOURCES lacks {entries}",
        "generated.ts: **/generated/** is not a generated entry of scope.py",
        ".prettierignore: add packages/chat-core/src/generated/",
        ".prettierignore: **/generated/** is not a generated folder of scope.py",
    ]
