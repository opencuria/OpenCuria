"""The entry point: content-blind logging and the server it starts."""

from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest
import structlog
import uvicorn

from push_proxy import __main__ as entry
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


@pytest.fixture
def served(monkeypatch) -> Iterator[dict[str, object]]:
    """Capture what main() hands to uvicorn instead of serving."""
    captured: dict[str, object] = {}

    def run(app: object, **options: object) -> None:
        captured.update(options, app=app)

    monkeypatch.setattr(uvicorn, "run", run)
    for name in ("HOST", "PORT", "LOG_LEVEL"):
        monkeypatch.delenv(name, raising=False)
    yield captured
    structlog.reset_defaults()


def test_the_program_listens_on_loopback_unless_host_says_otherwise(
    served, monkeypatch
):
    entry.main()
    assert (served["host"], served["port"]) == ("127.0.0.1", 8080)

    monkeypatch.setenv("HOST", "192.0.2.10")
    monkeypatch.setenv("PORT", "9000")
    entry.main()
    assert (served["host"], served["port"]) == ("192.0.2.10", 9000)


def test_the_server_never_trusts_forwarded_headers_itself(served, monkeypatch):
    monkeypatch.setenv("LOG_LEVEL", "warning")
    entry.main()

    assert served["app"] is entry.create_app_from_env
    assert served["factory"] is True
    assert served["proxy_headers"] is False
    assert served["log_level"] == "warning"
    assert logging.getLogger("httpx").level == logging.WARNING
