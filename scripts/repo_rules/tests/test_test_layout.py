import ast

from repo_rules.repository import python_body_has_logic
from repo_rules.test_layout import (
    Entry,
    entry_problems,
    expected_test,
    forward_problems,
    import_problems,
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
        "backend/apps/accounts/__init__.py": LOGIC,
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


# --- Import rule ----------------------------------------------------------

_SOURCE = {
    "runner/src/services/__init__.py": "",
    "runner/src/services/store.py": "class Store:\n    pass\n",
    "runner/src/services/manager.py": (
        "from .store import Store\n\n\nclass Manager(Store):\n    pass\n"
    ),
    "runner/src/services/other.py": "def f():\n    return 1\n",
    "runner/src/services/store_cache.py": "def h():\n    return 3\n",
    "runner/src/services/stop.sh": "kill 1\n",
    "runner/src/services/git/__init__.py": "",
    "runner/src/services/git/ops.py": "def g():\n    return 2\n",
}


def _import_problems(**tests: str) -> list[str]:
    texts = {**_SOURCE, **{f"runner/tests/services/{n}": t for n, t in tests.items()}}
    return import_problems(texts)


def test_a_test_importing_its_module_or_a_name_from_it_passes():
    assert not _import_problems(
        **{
            "test_store.py": "from src.services.store import Store\n",
            "test_other.py": "from src.services import other\n",
            "test_other_aspect.py": "import src.services.other as module\n",
            "test_git.py": "from src.services.git.ops import g\n",
        }
    )


def test_a_test_that_never_references_its_module_fails():
    assert _import_problems(
        **{"test_store.py": "from src.services import other, store_cache\n"}
    ) == [
        (
            "runner/tests/services/test_store.py: does not import src.services.store, "
            "the module it is named after"
        )
    ]


def test_patch_targets_and_file_names_reference_a_module():
    assert not _import_problems(
        **{
            "test_other.py": "patch('src.services.other.f')\n",
            "test_stop.py": "Path('stop.sh').read_text()\n",
            "test_stop_path.py": "run(f'{root}/services/stop.sh')\n",
        }
    )


def test_a_file_name_counts_only_as_a_whole_string_or_path_end():
    assert _import_problems(
        **{
            "test_stop.py": "# runs stop.sh\nrun('nonstop.sh', 'stop.sh.bak')\n",
        }
    ) == [
        (
            "runner/tests/services/test_stop.py: does not import src.services.stop, "
            "the module it is named after"
        )
    ]


def test_a_subclass_of_the_modules_class_references_it():
    # Manager inherits Store through a relative import in the source tree.
    assert not _import_problems(
        **{"test_store.py": "from src.services.manager import Manager\n"}
    )


def test_helpers_and_conftests_reference_one_step_deep():
    tests = {
        "store_fixtures.py": "from src.services.store import Store\n",
        "relay_fixtures.py": "from tests.services.store_fixtures import Store\n",
        "test_store.py": "from tests.services.store_fixtures import Store\n",
        "test_store_relay.py": "from tests.services.relay_fixtures import Store\n",
        "git/conftest.py": "from src.services.git import ops\n",
        "git/test_ops.py": "def test_ops(ops_fixture):\n    pass\n",
    }
    assert _import_problems(**tests) == [
        (
            "runner/tests/services/test_store_relay.py: does not import "
            "src.services.store, the module it is named after"
        )
    ]


def test_a_management_command_is_referenced_by_its_command_name():
    texts = {
        "backend/apps/a/__init__.py": "",
        "backend/apps/a/management/commands/sync_all.py": "def handle():\n    return 1\n",
        "backend/apps/a/tools.py": "def sync_all():\n    return 1\n",
        "backend/tests/apps/a/management/commands/test_sync_all.py": (
            "call_command('sync_all')\n"
        ),
        # Only commands go by their bare name; any other module by its import path.
        "backend/tests/apps/a/test_tools.py": "call_command('tools')\n",
        "backend/tests/apps/a/management/commands/test_sync_all_more.py": (
            "call_command('sync')\n"
        ),
    }

    assert import_problems(texts) == [
        (
            "backend/tests/apps/a/management/commands/test_sync_all_more.py: does not "
            "import apps.a.management.commands.sync_all, the module it is named after"
        ),
        (
            "backend/tests/apps/a/test_tools.py: does not import apps.a.tools, the "
            "module it is named after"
        ),
    ]
