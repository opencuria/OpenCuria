"""secret_safe events keep type names and frames, never exception messages."""

from __future__ import annotations

import json
import logging
import secrets

import structlog

from config.settings.logging_setup import drop_secret_messages, secret_safe_traceback
from tests.config.interpreter_fixtures import run_python
from tests.config.settings.test_logging_setup import DEVELOPMENT_ENV, PRODUCTION_ENV
from tests.support.rendered_logs import SECRET, rendered_logs

log = structlog.get_logger(__name__)

#: Logs a chained provider failure through structlog and the standard library,
#: once marked secret_safe and once unmarked, after Django set logging up.
PROBE = """
import logging
import os

import django
import structlog

django.setup()
log = structlog.get_logger("apps.secret_probe")
secret = os.environ["PROBE_SECRET"]


def provider_call():
    request_body = secret
    raise ValueError(f"provider answered 400: {request_body}")


def summarize():
    try:
        provider_call()
    except ValueError as exc:
        raise RuntimeError(f"summary failed: {secret}") from exc


for marked in (True, False):
    try:
        summarize()
    except RuntimeError:
        log.warning(f"structlog_{marked}", secret_safe=marked, exc_info=True)
        logging.getLogger("apps.foreign").warning(
            f"foreign_{marked}", exc_info=True, extra={"secret_safe": marked}
        )
"""


def _probe(env: dict[str, str]) -> str:
    """Run the probe in a fresh interpreter; return what it logged."""
    result = run_python(PROBE, PROBE_SECRET=PROBE_SECRET, **env)
    assert result.returncode == 0, result.stderr
    return result.stderr


PROBE_SECRET = secrets.token_hex(16)


def _provider_call(answer: str) -> None:
    raise ValueError(f"provider answered 400: {answer}")


def _chained_failure() -> RuntimeError:
    """Return a raised RuntimeError caused by a ValueError, both quoting SECRET."""
    try:
        try:
            _provider_call(SECRET)
        except ValueError as cause:
            raise RuntimeError(f"summary failed: {SECRET}") from cause
    except RuntimeError as failure:
        return failure
    raise AssertionError


def test_production_json_keeps_types_and_frames_of_every_cause() -> None:
    records = [json.loads(line) for line in _probe(PRODUCTION_ENV).splitlines()]
    events = {str(record["event"]): record for record in records}

    for name in ("structlog_True", "foreign_True"):
        exception = str(events[name]["exception"])
        assert exception.startswith("Traceback (most recent call last)")
        assert "ValueError\n\nThe above exception was the direct cause" in exception
        assert exception.rstrip().endswith("RuntimeError")
        assert ", in provider_call" in exception
        assert ", in summarize\n" in exception
        assert PROBE_SECRET not in exception
        assert "secret_safe" not in events[name]
    # Unmarked events keep the full text: the processor is selective.
    assert PROBE_SECRET in str(events["structlog_False"]["exception"])
    assert PROBE_SECRET in str(events["foreign_False"]["exception"])


def test_development_console_keeps_types_and_frames_of_every_cause() -> None:
    output = _probe(DEVELOPMENT_ENV)
    marked, unmarked = output.split("structlog_False", 1)

    assert "structlog_True" in marked
    assert "foreign_True" in marked
    assert marked.count("in provider_call") == 2
    assert marked.count("RuntimeError") == 2
    assert PROBE_SECRET not in marked
    assert "secret_safe" not in marked
    assert PROBE_SECRET in unmarked


def test_the_traceback_drops_messages_notes_and_locals() -> None:
    failure = _chained_failure()
    failure.add_note(f"note {SECRET}")

    text = secret_safe_traceback(failure)

    assert SECRET not in text
    assert "note" not in text
    assert text.splitlines()[-1] == "RuntimeError"
    assert ", in _provider_call\n    raise ValueError(" in text
    assert "The above exception was the direct cause" in text


def test_a_handled_context_is_kept_and_a_suppressed_one_is_not() -> None:
    def failure_during(context: BaseException, *, suppress: bool) -> KeyError:
        failure = KeyError(SECRET)
        failure.__context__ = context
        failure.__suppress_context__ = suppress
        return failure

    handled = secret_safe_traceback(failure_during(_chained_failure(), suppress=False))
    suppressed = secret_safe_traceback(
        failure_during(_chained_failure(), suppress=True)
    )

    assert "During handling of the above exception" in handled
    assert "RuntimeError" in handled
    assert handled.endswith("KeyError")
    assert suppressed == "KeyError"
    assert SECRET not in handled


def test_exception_group_members_are_named_without_messages() -> None:
    try:
        raise ExceptionGroup(SECRET, [OSError(SECRET), _chained_failure()])
    except ExceptionGroup as group:
        text = secret_safe_traceback(group)

    assert SECRET not in text
    assert "  +-- 1 of 2\n  | OSError" in text
    assert "  | RuntimeError" in text
    assert "  | ValueError" in text


def test_a_cyclic_chain_ends() -> None:
    first, second = ValueError(SECRET), KeyError(SECRET)
    first.__cause__, second.__cause__ = second, first

    assert secret_safe_traceback(first) == (
        "KeyError\n\nThe above exception was "
        "the direct cause of the following exception:\n\nValueError"
    )


def test_the_marker_is_removed_from_every_event() -> None:
    failure = _chained_failure()

    unmarked = drop_secret_messages(
        None, "warning", {"secret_safe": False, "exc_info": failure}
    )
    without_error = drop_secret_messages(None, "warning", {"secret_safe": True})
    from_tuple = drop_secret_messages(
        None,
        "warning",
        {
            "secret_safe": True,
            "exc_info": (RuntimeError, failure, failure.__traceback__),
        },
    )

    assert unmarked == {"exc_info": failure}
    assert without_error == {}
    assert set(from_tuple) == {"exception"}
    assert SECRET not in str(from_tuple["exception"])


def test_in_process_events_render_without_the_secret() -> None:
    with rendered_logs() as logs:
        try:
            raise _chained_failure()
        except RuntimeError:
            log.warning("probe_secret_safe", secret_safe=True, exc_info=True)
            logging.getLogger("apps.probe").exception(
                "probe_foreign", extra={"secret_safe": True}
            )

    logs.assert_secret_safe("probe_secret_safe")
    logs.assert_secret_safe("probe_foreign")
