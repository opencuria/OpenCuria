from repo_rules.secret_safe_logs import FullText, in_scope, log_problems

ADVICE = (
    "renders the exception text, which may quote provider answers, user input "
    "or credentials: pass secret_safe=True (or list it in FULL_TEXT with a reason)"
)
MODULE = """\
import structlog

log = structlog.get_logger(__name__)


async def run(task, exc):
    try:
        await task
    except Exception:
        log.warning("plain_failure", exc_info=True)
        log.exception("plain_exception", run_id=1)
        log.error("explicit_error", exc_info=exc)
        log.warning("opted_out", exc_info=True, secret_safe=False)
        log.warning("safe_failure", exc_info=True, secret_safe=True)
        log.exception("safe_exception", secret_safe=True)
        log.info("no_traceback", exc_info=False)
        log.info("type_only", error=type(exc).__name__)
    if task.exception() is not None:
        log.warning(EVENT, exc_info=True)
"""


def test_every_unmarked_exception_rendering_call_fails_with_its_line():
    problems = log_problems({"backend/apps/harness/runs/x.py": MODULE})

    assert problems == [
        f"backend/apps/harness/runs/x.py:10: plain_failure {ADVICE}",
        f"backend/apps/harness/runs/x.py:11: plain_exception {ADVICE}",
        f"backend/apps/harness/runs/x.py:12: explicit_error {ADVICE}",
        f"backend/apps/harness/runs/x.py:13: opted_out {ADVICE}",
        f"backend/apps/harness/runs/x.py:19: <dynamic> {ADVICE}",
    ]


def test_only_backend_production_code_is_checked():
    assert in_scope("backend/apps/credentials/oauth/tokens.py")
    assert in_scope("backend/common/realtime.py")
    assert in_scope("backend/config/routing.py")
    assert not in_scope("backend/tests/apps/test_x.py")
    assert not in_scope("backend/apps/harness/migrations/0001_initial.py")
    assert not in_scope("backend/typings/libvirt.pyi")
    assert not in_scope("runner/src/main.py")
    assert not in_scope("backend/README.md")
    assert log_problems({"runner/src/x.py": MODULE, "backend/tests/x.py": MODULE}) == []


def test_a_listed_call_keeps_its_text_and_a_stale_entry_fails():
    text = 'log.warning("kept", exc_info=True)\nlog.warning("dropped", exc_info=True)\n'
    full_text = (
        FullText("backend/common/a.py", "kept", "OS errors of a local socket only"),
        FullText("backend/common/a.py", "gone", "no longer logged"),
        FullText("backend/common/a.py", "dropped", " "),
    )

    assert log_problems({"backend/common/a.py": text}, full_text) == [
        "FULL_TEXT entry backend/common/a.py gone matches no log call",
        "FULL_TEXT entry backend/common/a.py dropped has no reason",
    ]


def test_unreadable_and_unparsable_files_are_skipped():
    assert log_problems({"backend/apps/a.py": None, "backend/apps/b.py": "def ("}) == []
