"""Logging keeps only the type of logged exceptions."""

from __future__ import annotations

from push_proxy.__main__ import exception_type_only


def test_logged_exceptions_keep_only_their_type():
    secret = "ab" * 32
    try:
        raise RuntimeError(secret)
    except RuntimeError as error:
        current = exception_type_only(None, "error", {"exc_info": True})
        given = exception_type_only(None, "error", {"exc_info": error})
    assert current == given == {"error": "RuntimeError"}
    assert exception_type_only(None, "info", {"event": "x"}) == {"event": "x"}
