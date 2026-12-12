from repo_rules.layout_imports import import_problems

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


def test_helpers_reference_one_step_deep():
    tests = {
        "store_fixtures.py": "from src.services.store import Store\n",
        "relay_fixtures.py": "from tests.services.store_fixtures import Store\n",
        "test_store.py": "from tests.services.store_fixtures import Store\n",
        "test_store_relay.py": "from tests.services.relay_fixtures import Store\n",
    }
    assert _import_problems(**tests) == [
        (
            "runner/tests/services/test_store_relay.py: does not import "
            "src.services.store, the module it is named after"
        )
    ]


CONFTEST = """\
import pytest

from src.services import other, store
from src.services.git import ops


def _build():
    return store.Store()


@pytest.fixture
def made_store():
    return _build()


@pytest.fixture
def store_pair(made_store):
    return made_store, made_store


@pytest.fixture(name="git_ops")
def git_ops_fixture():
    return ops


@pytest.fixture(autouse=True)
def other_everywhere():
    return other.f()
"""


def test_a_conftest_counts_through_the_fixtures_a_test_requests():
    tests = {
        "conftest.py": CONFTEST,
        # through a conftest function the fixture calls
        "test_store.py": "def test_store(made_store):\n    assert made_store\n",
        # through a fixture the requested fixture requests
        "test_store_pair.py": "def test_pair(store_pair):\n    assert store_pair\n",
        # a renamed fixture, from the conftest of a parent folder
        "git/test_ops.py": "def test_ops(git_ops):\n    assert git_ops\n",
        "test_store_marked.py": (
            "import pytest\n\n\n"
            "@pytest.mark.usefixtures('made_store')\n"
            "def test_marked():\n    pass\n"
        ),
        "test_store_lookup.py": (
            "def test_lookup(request):\n"
            "    assert request.getfixturevalue('made_store')\n"
        ),
        "test_store_indirect.py": (
            "import pytest\n\n\n"
            "@pytest.mark.parametrize('made_store, size', [(1, 2)], indirect=['made_store'])\n"
            "def test_indirect(made_store, size):\n    assert size\n"
        ),
    }
    assert not _import_problems(**tests)


def test_a_string_that_equals_a_fixture_name_requests_nothing():
    tests = {
        "conftest.py": CONFTEST,
        "test_store_named.py": (
            "def test_named():\n    assert 'made_store' != 'store_pair'\n"
        ),
    }
    assert _import_problems(**tests) == [
        (
            "runner/tests/services/test_store_named.py: does not import "
            "src.services.store, the module it is named after"
        )
    ]


def test_conftest_imports_and_autouse_fixtures_reference_nothing():
    tests = {
        "conftest.py": CONFTEST,
        # the conftest imports store and ops, but the test requests no fixture
        "test_store_plain.py": "def test_plain():\n    assert True\n",
        "git/test_ops_plain.py": "def test_plain(tmp_path):\n    assert tmp_path\n",
        # the autouse fixture is the only code that uses other
        "test_other.py": "def test_other():\n    assert True\n",
    }
    assert _import_problems(**tests) == [
        (
            "runner/tests/services/git/test_ops_plain.py: does not import "
            "src.services.git.ops, the module it is named after"
        ),
        (
            "runner/tests/services/test_other.py: does not import "
            "src.services.other, the module it is named after"
        ),
        (
            "runner/tests/services/test_store_plain.py: does not import "
            "src.services.store, the module it is named after"
        ),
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
