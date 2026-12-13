import pytest

from repo_rules.secret_safe_logs import (
    OWN_MESSAGES,
    SAFE_FUNCTIONS,
    Declared,
    FullText,
    in_scope,
    log_problems,
)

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
EXCEPTIONS = """\
class ServiceError(Exception):
    pass


class ConflictError(ServiceError):
    pass


class RunnerOfflineError(ConflictError):
    pass
"""
PATH = "backend/apps/harness/runs/x.py"
OWN = (Declared("ServiceError", "backend/common/exceptions.py", "API answers"),)
SAFE = (Declared("retry_delay", "backend/apps/harness/providers/retry.py", "seconds"),)
RETRY = "def retry_delay(attempt, error):\n    return 1.0\n"


def problems(texts, **declared):
    """Run the rule with the given declarations (none by default)."""
    declared.setdefault("own_messages", ())
    declared.setdefault("safe_functions", ())
    return log_problems(texts, (), **declared)


def leaks(body: str, **declared) -> list[str]:
    """Return 'line event name' of every field leak in a handler body."""
    module = (
        "async def run(task, attempt):\n"
        "    try:\n"
        "        await task\n"
        "    except Exception as exc:\n"
        + "".join(f"        {line}\n" for line in body.splitlines())
    )
    texts = {
        PATH: module,
        "backend/common/exceptions.py": EXCEPTIONS,
        "backend/apps/harness/providers/retry.py": RETRY,
    }
    found = problems(texts, **declared)
    return [
        f"{line.split(':')[1]} {line.split(' ')[1]} "
        f"{line.split(' logs the text of exception ')[1].split(' ')[0]}"
        for line in found
    ]


def test_every_unmarked_exception_rendering_call_fails_with_its_line():
    assert problems({PATH: MODULE}) == [
        f"{PATH}:10: plain_failure {ADVICE}",
        f"{PATH}:11: plain_exception {ADVICE}",
        f"{PATH}:12: explicit_error {ADVICE}",
        f"{PATH}:13: opted_out {ADVICE}",
        f"{PATH}:19: <dynamic> {ADVICE}",
    ]


@pytest.mark.parametrize(
    "field",
    [
        "error=str(exc)",
        "error=repr(exc)",
        'error=f"{type(exc).__name__}: {exc}"',
        "error=str(exc).strip().splitlines()[0][:200]",
        "error=exc.args",
        "error=exc.args[0]",
        "error=exc",
        "detail=exc.message",
        "error=note(exc)",
        "errors=exc.errors()",
        "errors=exc.errors(include_input=True)",
        "error='%s' % exc",
        "error='{}'.format(exc)",
    ],
)
def test_a_field_with_the_text_of_an_exception_fails(field):
    assert leaks(f'log.warning("failed", {field})') == ["5 failed 'exc'"]


def test_positional_arguments_and_the_event_count_as_fields():
    body = (
        'log.info("verify unavailable %s: %s", workspace_id, exc)\nlog.info(f"{exc}")'
    )

    assert leaks(body) == ["5 verify 'exc'", "6 <dynamic> 'exc'"]


@pytest.mark.parametrize(
    "field",
    [
        "error_type=type(exc).__name__",
        'error=f"{type(exc).__name__}"',
        "error=exc.__class__.__name__",
        "status=exc.status_code",
        "status=getattr(exc, 'status_code', None)",
        "provider=exc.provider",
        "code=exc.code",
        "errors=exc.errors(include_url=False, include_input=False)",
        "retried=isinstance(exc, TimeoutError)",
        "delay=retry_delay(attempt, error=exc)",
        "exc_info=exc, secret_safe=True",
    ],
)
def test_type_names_safe_attributes_and_safe_functions_pass(field):
    assert leaks(f'log.warning("failed", {field})', safe_functions=SAFE) == []


def test_unlisted_attributes_getattr_and_functions_fail():
    body = (
        "log.warning('a', detail=exc.stderr)\n"
        "log.warning('b', detail=getattr(exc, 'stderr', ''))\n"
        "log.warning('c', delay=retry_delay(attempt, error=exc))"
    )

    assert leaks(body) == ["5 a 'exc'", "6 b 'exc'", "7 c 'exc'"]


def test_a_variable_assigned_from_an_exception_text_is_an_exception_too():
    body = (
        "message = str(exc).splitlines()[0]\n"
        "cause = first_leaf(exc)\n"
        "delay = retry_delay(attempt, error=exc)\n"
        "log.warning('text', error=message)\n"
        "log.warning('cause', cause=type(cause).__name__)\n"
        "log.warning('note', cause=note(cause))\n"
        "log.warning('delay', delay_seconds=delay)"
    )

    assert leaks(body, safe_functions=SAFE) == ["8 text 'message'", "10 note 'cause'"]


def test_annotated_tuple_and_bound_fields_carry_the_text_too():
    body = (
        "message: str = str(exc)\n"
        "kind, text = type(exc).__name__, str(exc)\n"
        "first, *rest = str(exc).split()\n"
        "log.warning('annotated', error=message)\n"
        "log.warning('kind', kind=kind)\n"
        "log.warning('text', error=text)\n"
        "log.warning('rest', error=rest)\n"
        "bound = log.bind(error=str(exc))\n"
        "log.new(cause=first)"
    )

    assert leaks(body) == [
        "8 annotated 'message'",
        "10 text 'text'",
        "11 rest 'rest'",
        "12 <dynamic> 'exc'",
        "13 <dynamic> 'first'",
    ]


def test_members_of_exception_groups_and_gathered_failures_are_exceptions():
    module = """\
import asyncio


async def run(tasks):
    try:
        await asyncio.gather(*tasks)
    except* OSError as group:
        for failure in group.exceptions:
            log.warning("member", error=str(failure))
    results = await asyncio.gather(*tasks, return_exceptions=True)
    texts = [str(result) for result in results]
    for result in results:
        log.warning("gathered", error=str(result))
    log.warning("joined", errors=texts)
    counts = await asyncio.gather(*tasks, return_exceptions=False)
    for count in counts:
        log.info("count", count=count)
"""

    found = problems({PATH: module})

    assert [line.split(" ", 2)[1] for line in found] == ["member", "gathered", "joined"]


def test_annotated_parameters_variables_and_task_exceptions_are_exceptions():
    module = """\
def failed(exc: Exception, item: Outcome | BaseException, count: int):
    error: BaseException = item
    log.warning("param", error=str(exc))
    log.warning("union", error=str(item))
    log.warning("annotated", error=str(error))
    log.warning("plain", count=str(count))


def done(task):
    exc = task.exception()
    log.error("task", error=str(exc))
"""

    found = problems({PATH: module})

    assert [line.split(" ", 2)[:2] for line in found] == [
        [f"{PATH}:3:", "param"],
        [f"{PATH}:4:", "union"],
        [f"{PATH}:5:", "annotated"],
        [f"{PATH}:11:", "task"],
    ]


def test_a_handler_name_is_an_exception_only_inside_its_handler():
    module = """\
def run(task):
    exc = "label"
    log.info("before", label=str(exc))
    try:
        task()
    except RuntimeError as exc:
        log.warning("inside", error=str(exc))
"""

    found = problems({PATH: module})

    assert [line.split(" ", 2)[1] for line in found] == ["inside"]


def test_own_message_types_and_their_subclasses_may_be_logged_with_text():
    body = (
        "try:\n"
        "    await task\n"
        "except RunnerOfflineError as offline:\n"
        "    log.warning('own', error=str(offline))\n"
        "except (ConflictError, RuntimeError) as mixed:\n"
        "    log.warning('mixed', error=str(mixed))\n"
        "log.warning('foreign', error=str(exc))"
    )

    assert leaks(body, own_messages=OWN) == ["10 mixed 'mixed'", "11 foreign 'exc'"]
    assert leaks(body) == [
        "8 own 'offline'",
        "10 mixed 'mixed'",
        "11 foreign 'exc'",
    ]


def test_a_class_name_defined_twice_is_own_only_if_both_derive_from_an_own_type():
    duplicate = "class ConflictError(Exception):\n    pass\n"
    module = (
        "def run(task):\n"
        "    try:\n"
        "        task()\n"
        "    except ConflictError as exc:\n"
        "        log.warning('conflict', error=str(exc))\n"
    )
    texts = {PATH: module, "backend/common/exceptions.py": EXCEPTIONS}

    assert problems(texts, own_messages=OWN) == []
    texts["backend/apps/other/errors.py"] = duplicate
    assert len(problems(texts, own_messages=OWN)) == 1


def test_stale_or_unreasoned_declarations_fail():
    declared = (
        Declared("ServiceError", "backend/common/exceptions.py", " "),
        Declared("GoneError", "backend/common/exceptions.py", "removed"),
    )
    functions = (
        Declared("retry_delay", "backend/apps/harness/providers/retry.py", "seconds"),
        Declared("ServiceError", "backend/common/exceptions.py", "a class"),
    )
    texts = {
        "backend/common/exceptions.py": EXCEPTIONS,
        "backend/apps/harness/providers/retry.py": RETRY,
    }

    assert problems(texts, own_messages=declared, safe_functions=functions) == [
        "OWN_MESSAGES entry ServiceError has no reason",
        "OWN_MESSAGES entry GoneError is not defined in backend/common/exceptions.py",
        (
            "SAFE_FUNCTIONS entry ServiceError is not defined in "
            "backend/common/exceptions.py"
        ),
    ]


def test_the_shipped_declarations_carry_reasons():
    for entry in (*OWN_MESSAGES, *SAFE_FUNCTIONS):
        assert entry.reason.strip()
        assert in_scope(entry.path)


def test_only_backend_production_code_is_checked():
    assert in_scope("backend/apps/credentials/oauth/tokens.py")
    assert in_scope("backend/common/realtime.py")
    assert in_scope("backend/config/routing.py")
    assert not in_scope("backend/tests/apps/test_x.py")
    assert not in_scope("backend/apps/harness/migrations/0001_initial.py")
    assert not in_scope("backend/typings/libvirt.pyi")
    assert not in_scope("runner/src/main.py")
    assert not in_scope("backend/README.md")
    assert problems({"runner/src/x.py": MODULE, "backend/tests/x.py": MODULE}) == []


def test_a_listed_call_keeps_its_text_and_a_stale_entry_fails():
    text = (
        'log.warning("kept", exc_info=True)\n'
        'log.warning("dropped", exc_info=True)\n'
        "try:\n"
        "    pass\n"
        "except OSError as exc:\n"
        '    log.warning("field", error=str(exc))\n'
    )
    full_text = (
        FullText("backend/common/a.py", "kept", "OS errors of a local socket only"),
        FullText("backend/common/a.py", "field", "OS errors of a local socket only"),
        FullText("backend/common/a.py", "gone", "no longer logged"),
        FullText("backend/common/a.py", "dropped", " "),
    )

    assert log_problems({"backend/common/a.py": text}, full_text, (), ()) == [
        "FULL_TEXT entry backend/common/a.py gone matches no log call",
        "FULL_TEXT entry backend/common/a.py dropped has no reason",
    ]


def test_unreadable_and_unparsable_files_are_skipped():
    assert problems({"backend/apps/a.py": None, "backend/apps/b.py": "def ("}) == []
