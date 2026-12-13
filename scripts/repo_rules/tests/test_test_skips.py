from repo_rules.test_skips import (
    POSTGRESQL_FILES,
    Expected,
    Skip,
    skip_problems,
    skips,
    workflow_problems,
)

REPORT = """\
<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="pytest">
<testcase classname="tests.apps.runners.repositories.test_workspaces" name="test_lock" time="0.1">\
<skipped type="pytest.skip" message="Row locking is unsupported by this database">x</skipped></testcase>
<testcase classname="tests.common.test_utils" name="test_ok" time="0.1" />
<testcase classname="tests.common.test_relay.RelayTests" name="test_cross" time="0.1">\
<skipped type="pytest.skip" message="redis-server is required &amp; missing">x</skipped></testcase>
</testsuite></testsuites>
"""


def test_the_report_names_every_skip_with_its_message():
    assert skips(REPORT) == [
        Skip(
            "tests.apps.runners.repositories.test_workspaces",
            "test_lock",
            "Row locking is unsupported by this database",
        ),
        Skip(
            "tests.common.test_relay.RelayTests",
            "test_cross",
            "redis-server is required & missing",
        ),
    ]


def test_only_expected_skips_pass():
    found = skips(REPORT)

    assert skip_problems("backend", found) == [
        (
            "backend: tests.common.test_relay.RelayTests::test_cross skipped "
            "('redis-server is required & missing'): CI must run it; install what it "
            "needs"
        )
    ]
    assert skip_problems("push-proxy", []) == []


def test_a_postgresql_only_skip_must_lie_in_the_postgresql_job():
    found = [
        Skip(
            "tests.apps.x.test_new_locks",
            "test_lock",
            "requires real PostgreSQL row locks",
        ),
        Skip("tests.apps.y.test_y.Cases", "test_listed", "PostgreSQL only"),
    ]
    expected = {"backend": (Expected("postgres|row lock", "SQLite"),)}

    assert skip_problems("backend", found, expected, ["tests/apps/y/test_y.py"]) == [
        (
            "backend: tests.apps.x.test_new_locks::test_lock skipped ('requires real "
            "PostgreSQL row locks'): PostgreSQL-only, but the PostgreSQL job does not "
            "run its file; add it to POSTGRESQL_FILES and ci.yml"
        )
    ]


def test_the_workflow_runs_exactly_the_postgresql_files():
    listed = "".join(f"          {path}\n" for path in POSTGRESQL_FILES)
    workflow = f"run: >-\n  pytest --ds=tests.support.settings_postgresql\n{listed}"

    assert workflow_problems(workflow) == []
    assert workflow_problems(workflow.replace(f"          {POSTGRESQL_FILES[0]}\n", ""))
