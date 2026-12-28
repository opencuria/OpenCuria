from repo_rules.test_skips import Expected, Skip, skip_problems, skips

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
    expected = {"runner": (Expected("^row locking is unsupported", "no such lock"),)}

    assert skip_problems("runner", found, expected) == [
        (
            "runner: tests.common.test_relay.RelayTests::test_cross skipped "
            "('redis-server is required & missing'): CI must run it; install what it "
            "needs"
        )
    ]
    assert skip_problems("push-proxy", []) == []


def test_the_backend_job_runs_every_test():
    assert len(skip_problems("backend", skips(REPORT))) == 2


def test_required_release_suites_must_run_successfully():
    from repo_rules.test_skips import missing_suites

    report = """
        <testcase classname="tests.test_handles" name="test_one" />
        <testcase classname="tests.test_app_limits.Limits" name="test_two" />
        <testcase classname="tests.test_logs_other" name="test_unrelated" />
        <testcase classname="tests.test_logs" name="test_error"><error/></testcase>
        <testcase classname="tests.test_logs" name="test_fail"><failure/></testcase>
        <testcase classname="tests.test_logs" name="test_skip"><skipped/></testcase>
    """
    assert missing_suites("push-proxy", report) == [
        "push-proxy: no passing test in tests.test_logs"
    ]
    report += '<testcase classname="tests.test_logs" name="test_real" />'
    assert missing_suites("push-proxy", report) == []


def test_scripts_keep_the_package_in_the_report_name():
    from repo_rules.test_skips import missing_suites

    report = '<testcase classname="release.tests.test_publish" name="test_ok" />'
    missing = missing_suites("scripts", report)
    assert "scripts: no passing test in release.tests.test_publish" not in missing
    assert "scripts: no passing test in release.tests.test_withdraw" in missing
