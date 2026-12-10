"""Exceptions reach the relay's log lines as their type only."""

from __future__ import annotations

import sys

import structlog

from push_proxy.logs import content_blind_logger, exception_type_only

SECRET = "ab" * 32


def test_logged_exceptions_keep_only_their_type():
    try:
        raise RuntimeError(SECRET)
    except RuntimeError as error:
        current = exception_type_only(None, "error", {"exc_info": True})
        given = exception_type_only(None, "error", {"exc_info": error})
        record = exception_type_only(None, "error", {"exc_info": sys.exc_info()})
    assert current == given == record == {"error": "RuntimeError"}
    assert exception_type_only(None, "info", {"event": "x"}) == {"event": "x"}


def test_the_content_blind_logger_drops_exception_text_under_any_setup(
    capsys, logging_state
):
    structlog.reset_defaults()
    try:
        raise RuntimeError(SECRET)
    except RuntimeError:
        content_blind_logger().exception("request_failed", path="/v1/push")

    logged = capsys.readouterr().out
    assert "request_failed" in logged
    assert "error=RuntimeError" in logged
    assert SECRET not in logged
    assert "Traceback" not in logged
