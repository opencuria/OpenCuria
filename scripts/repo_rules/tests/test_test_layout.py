import ast

from repo_rules.repository import python_body_has_logic
from repo_rules.test_layout import (
    Entry,
    decisions,
    entry_problems,
    expected_test,
    forward_problems,
    is_helper,
    logic_functions,
    missing_tests,
)

LOGIC = "def run(value):\n    return value.strip()\n"
DECLARATIONS = (
    "from typing import Protocol\n\n\n"
    "class Store(Protocol):\n"
    "    def get(self, key: str) -> str: ...\n\n\n"
    "class Base:\n"
    '    def name(self) -> str:\n        """The name."""\n        return "base"\n\n'
    "    def load(self) -> None:\n        raise NotImplementedError\n\n"
    "    def close(self) -> None:\n        pass\n"
)


def test_tests_named_after_a_module_of_the_mirrored_folder_pass():
    texts = {
        "backend/apps/harness/sessions/access.py": LOGIC,
        "backend/tests/apps/harness/sessions/test_access.py": "x = 1\n",
        "backend/tests/apps/harness/sessions/test_access_scopes.py": "x = 1\n",
        "runner/src/services/git/branches.py": LOGIC,
        "runner/tests/services/git/test_branches.py": "x = 1\n",
        "push-proxy/push_proxy/app.py": LOGIC,
        "push-proxy/tests/test_app_limits.py": "x = 1\n",
        "backend/manage.py": LOGIC,
        "backend/tests/test_manage.py": "x = 1\n",
    }

    assert forward_problems(texts) == []


def test_a_test_may_be_named_after_a_package_or_a_shipped_script():
    texts = {
        "backend/apps/harness/sessions/access.py": LOGIC,
        "backend/tests/apps/harness/test_sessions_reads.py": "x = 1\n",
        "backend/apps/runners/scripts/qemu_desktop_session.sh": "echo hi\n",
        "backend/tests/apps/runners/scripts/test_qemu_desktop_session.py": "x = 1\n",
        "backend/systemd/install-recovery-service.sh": "echo hi\n",
        "backend/tests/systemd/test_install_recovery_service.py": "x = 1\n",
        "backend/entrypoint.sh": "exec uvicorn\n",
        "backend/tests/test_entrypoint.py": "x = 1\n",
    }

    assert forward_problems(texts) == []


def test_a_top_level_package_is_no_subject_outside_tests_project():
    texts = {
        "backend/apps/accounts/api.py": LOGIC,
        "backend/common/utils.py": LOGIC,
        "backend/config/settings/base.py": LOGIC,
        "backend/tests/test_apps_accounts.py": "x = 1\n",
        "backend/tests/test_common_utils.py": "x = 1\n",
        "backend/tests/apps/test_accounts_api.py": "x = 1\n",
        "backend/tests/config/test_settings.py": "x = 1\n",
        "runner/src/services/git/branches.py": LOGIC,
        "runner/tests/test_services_git.py": "x = 1\n",
        "runner/tests/services/test_git_reads.py": "x = 1\n",
    }

    assert forward_problems(texts) == [
        (
            "backend/tests/test_apps_accounts.py: no module 'apps_accounts' in "
            "backend/; name a test test_<module>[_<aspect>].py after the module it "
            "tests, tests of the whole project live in backend/tests/project/"
        ),
        (
            "backend/tests/test_common_utils.py: no module 'common_utils' in "
            "backend/; name a test test_<module>[_<aspect>].py after the module it "
            "tests, tests of the whole project live in backend/tests/project/"
        ),
        (
            "runner/tests/test_services_git.py: no module 'services_git' in "
            "runner/src/; name a test test_<module>[_<aspect>].py after the module it "
            "tests, tests of the whole project live in runner/tests/project/"
        ),
    ]


def test_tests_are_named_after_python_modules_and_shell_scripts_only():
    texts = {
        "runner/src/runtime/qemu/windows/setup.ps1": "Write-Host hi\n",
        "runner/src/runtime/qemu/windows/autounattend.xml": "<x/>\n",
        "runner/src/runtime/artifact_manifest.json": "{}\n",
        "runner/src/runtime/qemu/windows/configure.sh": "echo hi\n",
        "runner/tests/runtime/qemu/windows/test_setup.py": "x = 1\n",
        "runner/tests/runtime/qemu/windows/test_autounattend.py": "x = 1\n",
        "runner/tests/runtime/test_artifact_manifest.py": "x = 1\n",
        "runner/tests/runtime/qemu/windows/test_configure.py": "x = 1\n",
    }

    assert [problem.split(":")[0] for problem in forward_problems(texts)] == [
        "runner/tests/runtime/qemu/windows/test_autounattend.py",
        "runner/tests/runtime/qemu/windows/test_setup.py",
        "runner/tests/runtime/test_artifact_manifest.py",
    ]


def test_a_test_named_after_no_module_fails():
    texts = {
        "backend/apps/runners/services/deletion.py": LOGIC,
        "backend/tests/apps/runners/services/test_removal.py": "x = 1\n",
        "runner/src/main.py": LOGIC,
        "runner/tests/qemu/test_main.py": "x = 1\n",
    }

    assert forward_problems(texts) == [
        (
            "backend/tests/apps/runners/services/test_removal.py: no module 'removal' "
            "in backend/apps/runners/services/; name a test test_<module>[_<aspect>].py "
            "after the module it tests, tests of the whole project live in "
            "backend/tests/project/"
        ),
        (
            "runner/tests/qemu/test_main.py: no module 'main' in runner/src/qemu/; name "
            "a test test_<module>[_<aspect>].py after the module it tests, tests of the "
            "whole project live in runner/tests/project/"
        ),
    ]


def test_the_longest_module_name_wins():
    texts = {
        "runner/src/services/git.py": LOGIC,
        "runner/src/services/git_sync.py": LOGIC,
        "runner/tests/services/test_git_sync_retries.py": "x = 1\n",
    }

    assert forward_problems(texts) == []
    assert [item.path for item in missing_tests(texts)] == [
        "runner/src/services/git.py"
    ]


def test_a_module_name_matches_whole_words_only():
    texts = {
        "push-proxy/push_proxy/vapid.py": LOGIC,
        "push-proxy/tests/test_vapidkeys.py": "x = 1\n",
    }

    assert forward_problems(texts) == [
        (
            "push-proxy/tests/test_vapidkeys.py: no module 'vapidkeys' in "
            "push-proxy/push_proxy/; name a test test_<module>[_<aspect>].py after the "
            "module it tests, tests of the whole project live in "
            "push-proxy/tests/project/"
        )
    ]


def test_whole_project_tests_live_in_tests_project():
    texts = {
        "backend/tests/project/test_boundaries.py": "x = 1\n",
        "runner/tests/project/test_guest_python.py": "x = 1\n",
        "runner/tests/test_guest_python.py": "x = 1\n",
    }

    assert forward_problems(texts) == [
        (
            "runner/tests/test_guest_python.py: no module 'guest_python' in runner/src/; "
            "name a test test_<module>[_<aspect>].py after the module it tests, tests of "
            "the whole project live in runner/tests/project/"
        )
    ]


def test_test_code_in_tests_is_a_test_file_or_a_named_helper():
    texts = {
        "backend/tests/apps/runners/factories.py": "x = 1\n",
        "backend/tests/apps/harness/conftest.py": "x = 1\n",
        "backend/tests/apps/harness/__init__.py": "",
        "backend/tests/apps/harness/fakes_fixtures.py": "x = 1\n",
        "runner/tests/support/runtime.py": "x = 1\n",
        "runner/tests/support/test_helpers.py": "x = 1\n",
        "runner/tests/fixtures/sample.json": "{}\n",
        "backend/tests/apps/harness/helpers.py": "x = 1\n",
    }

    assert forward_problems(texts) == [
        (
            "backend/tests/apps/harness/helpers.py: test code in backend/tests/ is a test "
            "file test_<module>[_<aspect>].py or a named helper (conftest.py, "
            "factories.py, *_fixtures.py, support/)"
        ),
        (
            "runner/tests/support/test_helpers.py: no module 'helpers' in "
            "runner/src/support/; name a test test_<module>[_<aspect>].py after the "
            "module it tests, tests of the whole project live in runner/tests/project/"
        ),
    ]


def test_tests_inside_the_source_tree_fail():
    texts = {
        "backend/apps/accounts/api.py": LOGIC,
        "backend/apps/accounts/tests/test_api.py": "x = 1\n",
        "backend/apps/accounts/tests/conftest.py": "x = 1\n",
        "backend/apps/plugins/tests/factories.py": "x = 1\n",
        "backend/apps/plugins/tests/__init__.py": "",
        "backend/apps/licensing/tests.py": "x = 1\n",
        "backend/conftest.py": "x = 1\n",
        "runner/src/test_main.py": "x = 1\n",
        "runner/src/services/testsuite.py": LOGIC,
    }

    assert forward_problems(texts) == [
        (
            "backend/apps/accounts/tests/conftest.py: tests live in backend/tests/, "
            "mirroring the source tree"
        ),
        (
            "backend/apps/accounts/tests/test_api.py: tests live in backend/tests/, "
            "mirroring the source tree"
        ),
        (
            "backend/apps/licensing/tests.py: tests live in backend/tests/, mirroring "
            "the source tree"
        ),
        (
            "backend/apps/plugins/tests/__init__.py: tests live in backend/tests/, "
            "mirroring the source tree"
        ),
        (
            "backend/apps/plugins/tests/factories.py: tests live in backend/tests/, "
            "mirroring the source tree"
        ),
        "runner/src/test_main.py: tests live in runner/tests/, mirroring the source tree",
    ]


def test_helpers_have_the_allowed_names():
    assert is_helper("backend/tests/apps/accounts/factories.py")
    assert is_helper("backend/tests/apps/harness/engines/claude/bridge_fixtures.py")
    assert is_helper("runner/tests/support/qemu.py")
    assert is_helper("backend/tests/apps/harness/support/fakes.py")
    assert is_helper("push-proxy/tests/conftest.py")
    assert not is_helper("backend/tests/apps/harness/fakes.py")
    assert not is_helper("backend/apps/harness/support/fakes.py")


def test_function_bodies_that_only_declare_are_not_logic():
    assert logic_functions(DECLARATIONS) == 0
    assert logic_functions(LOGIC) == 1
    assert logic_functions("X = compute()\n") == 0
    assert logic_functions("def broken(:\n") == 1
    nested = "def outer():\n    def inner():\n        return go()\n    return inner\n"
    assert logic_functions(nested) == 2


def test_a_single_statement_is_logic_unless_it_declares():
    def body(source: str) -> bool:
        function = ast.parse(source).body[0]
        assert isinstance(function, ast.FunctionDef)
        return python_body_has_logic(function.body)

    assert not body("def f():\n    return None\n")
    assert not body("def f():\n    return\n")
    assert not body("def f():\n    raise NotImplementedError('subclass')\n")
    assert body("def f():\n    raise ValueError('no')\n")
    assert body("def f(self):\n    return self.name\n")
    assert body("def f():\n    go()\n")


def test_modules_with_logic_and_no_test_are_missing():
    texts = {
        "backend/apps/accounts/services/keys.py": LOGIC + LOGIC.replace("run", "two"),
        "backend/apps/accounts/schemas.py": DECLARATIONS,
        "backend/apps/accounts/api.py": LOGIC,
        "backend/tests/apps/accounts/test_api.py": "x = 1\n",
        "backend/apps/accounts/__init__.py": "from .api import router\n",
        "backend/apps/accounts/apps.py": LOGIC,
        "backend/config/apps.py": LOGIC,
        "backend/apps/mcp_app/tools/apps.py": LOGIC,
        "backend/apps/accounts/migrations/0002_backfill.py": LOGIC,
        "backend/common/generated/realtime_runner.py": LOGIC,
        "runner/src/runtime/qemu/storage.py": LOGIC,
        "push-proxy/push_proxy/vapid.py": LOGIC,
        "push-proxy/tests/project/test_vapid.py": "x = 1\n",
    }

    missing = missing_tests(texts)

    assert [str(item) for item in missing] == [
        (
            "backend/apps/accounts/services/keys.py: logic without a test; expected "
            "backend/tests/apps/accounts/services/test_keys[_<aspect>].py"
        ),
        (
            "backend/apps/mcp_app/tools/apps.py: logic without a test; expected "
            "backend/tests/apps/mcp_app/tools/test_apps[_<aspect>].py"
        ),
        (
            "push-proxy/push_proxy/vapid.py: logic without a test; expected "
            "push-proxy/tests/test_vapid[_<aspect>].py"
        ),
        (
            "runner/src/runtime/qemu/storage.py: logic without a test; expected "
            "runner/tests/runtime/qemu/test_storage[_<aspect>].py"
        ),
    ]
    assert [
        (item.project, item.area, item.functions, item.lines) for item in missing
    ] == [
        ("backend", "backend/apps/accounts/services", 2, 4),
        ("backend", "backend/apps/mcp_app/tools", 1, 2),
        ("push-proxy", "push-proxy/push_proxy", 1, 2),
        ("runner", "runner/src/runtime", 1, 2),
    ]


WIRING = (
    "class AppsConfig:\n"
    "    def ready(self):\n"
    "        from . import signals\n\n"
    "        signals.connect(self)\n"
)


def test_wiring_is_out_of_scope_only_while_it_stays_wiring():
    texts = {
        "backend/apps/accounts/__init__.py": "from .api import router\n",
        "backend/apps/accounts/apps.py": WIRING,
        "backend/apps/billing/__init__.py": LOGIC,
        "backend/apps/billing/apps.py": WIRING.replace(
            "        signals", "        if self.name:\n            signals"
        ),
        "backend/apps/billing/enums.py": (
            "from typing import TYPE_CHECKING\n\n"
            "if TYPE_CHECKING:\n    from x import Y\n\n"
            "VALUES = [value for value in (1, 2)]\n"
        ),
        "backend/apps/billing/schemas.py": "LIMIT = 5 if FLAG else 3\n",
        "backend/apps/notes/__init__.py": LOGIC,
        "backend/tests/apps/test_notes.py": "x = 1\n",
        "runner/src/__init__.py": "if sys.version_info < (3, 10):\n    raise SystemExit\n",
    }

    assert [str(item) for item in missing_tests(texts)] == [
        (
            "backend/apps/billing/__init__.py: logic without a test; expected "
            "backend/tests/apps/test_billing[_<aspect>].py"
        ),
        (
            "backend/apps/billing/apps.py: logic without a test; expected "
            "backend/tests/apps/billing/test_apps[_<aspect>].py"
        ),
        (
            "backend/apps/billing/schemas.py: logic without a test; expected "
            "backend/tests/apps/billing/test_schemas[_<aspect>].py"
        ),
        (
            "runner/src/__init__.py: logic without a test; expected none: move "
            "the logic of the top-level package src into a module"
        ),
    ]


def test_decisions_outside_functions_are_logic():
    def outside(source: str) -> int:
        return decisions(ast.parse(source).body, in_functions=False)

    assert outside("class A:\n    if FLAG:\n        x = 1\n") == 1
    assert outside("for item in ITEMS:\n    register(item)\n") == 1
    assert outside("try:\n    import a\nexcept ImportError:\n    a = None\n") == 1
    assert outside("X = [v for v in VALUES if v]\nY = 1 if Z else 2\n") == 2
    assert outside("if TYPE_CHECKING:\n    import a\nelif X:\n    import b\n") == 1
    assert outside("if typing.TYPE_CHECKING:\n    import a\n") == 0
    assert outside("X = [v for v in VALUES]\nY = A or B\n") == 0
    function = "def f():\n    if x:\n        return 1\n    return 2\n"
    assert outside(function) == 0
    assert decisions(ast.parse(function).body, in_functions=True) == 1


def test_an_entry_point_is_excused_with_a_reason():
    texts = {
        "backend/manage.py": LOGIC,
        "runner/src/__main__.py": LOGIC,
        "runner/src/main.py": LOGIC,
        "runner/tests/test_main.py": "x = 1\n",
    }
    entry_points = (
        Entry("backend/manage.py", "Django's command line."),
        Entry("runner/src/__main__.py", "python -m src."),
    )

    assert missing_tests(texts, entry_points) == []
    assert [item.path for item in missing_tests(texts, ())] == [
        "backend/manage.py",
        "runner/src/__main__.py",
    ]
    assert (
        expected_test("backend/manage.py") == "backend/tests/test_manage[_<aspect>].py"
    )


def test_an_entry_point_needs_a_reason_and_an_excused_file():
    texts = {
        "backend/manage.py": LOGIC,
        "runner/src/main.py": LOGIC,
        "runner/tests/test_main.py": "x = 1\n",
        "push-proxy/push_proxy/__main__.py": "from push_proxy.app import main\n",
    }
    entry_points = (
        Entry("backend/manage.py", ""),
        Entry("runner/src/main.py", "Tested anyway."),
        Entry("push-proxy/push_proxy/__main__.py", "No logic."),
    )

    assert entry_problems(texts, (), entry_points) == [
        "backend/manage.py: an entry point needs a reason",
        (
            "runner/src/main.py: stale entry point, every file it matches has a test or "
            "no logic"
        ),
        (
            "push-proxy/push_proxy/__main__.py: stale entry point, every file it matches "
            "has a test or no logic"
        ),
    ]


def test_a_helper_entry_that_matches_no_file_is_stale():
    helpers = (
        Entry("*/tests/**/factories.py", "factories"),
        Entry("*/tests/**/gone/**", "nothing"),
    )

    assert entry_problems({"backend/tests/apps/a/factories.py": "x"}, helpers, ()) == [
        "*/tests/**/gone/**: stale helper entry, it matches no tracked file"
    ]
