"""The entry point: content-blind logging and the server it starts."""

from __future__ import annotations

import json
import logging
import logging.config
import sys

import pytest
import uvicorn
from uvicorn.config import LOGGING_CONFIG

from push_proxy import __main__ as entry
from push_proxy.__main__ import exception_type_only


def test_logged_exceptions_keep_only_their_type():
    secret = "ab" * 32
    try:
        raise RuntimeError(secret)
    except RuntimeError as error:
        current = exception_type_only(None, "error", {"exc_info": True})
        given = exception_type_only(None, "error", {"exc_info": error})
        record = exception_type_only(None, "error", {"exc_info": sys.exc_info()})
    assert current == given == record == {"error": "RuntimeError"}
    assert exception_type_only(None, "info", {"event": "x"}) == {"event": "x"}


@pytest.fixture
def served(monkeypatch, logging_state) -> dict[str, object]:
    """Capture what main() hands to uvicorn instead of serving."""
    captured: dict[str, object] = {}

    def run(app: object, **options: object) -> None:
        captured.update(options, app=app)

    monkeypatch.setattr(uvicorn, "run", run)
    for name in ("HOST", "PORT", "LOG_LEVEL"):
        monkeypatch.delenv(name, raising=False)
    return captured


def test_server_records_are_json_lines_without_exception_text(served, capfd):
    # Uvicorn's own text handlers, as an earlier uvicorn.Config would leave them.
    logging.config.dictConfig(LOGGING_CONFIG)
    entry.main()
    # What uvicorn.run does with the options main() passed before it serves.
    uvicorn.Config(
        entry.create_app_from_env,
        factory=True,
        log_config=served.get("log_config", LOGGING_CONFIG),
        log_level=served["log_level"],
        access_log=False,
    )
    secret = "ab" * 32
    server = logging.getLogger("uvicorn.error")
    server.info("Started server process [%d]", 7)
    try:
        raise RuntimeError(secret)
    except RuntimeError:
        server.exception("Exception in ASGI application")
    logging.getLogger("uvicorn.error").debug("below the level")

    written = capfd.readouterr()
    lines = [json.loads(line) for line in written.err.splitlines()]
    assert [{k: v for k, v in line.items() if k != "timestamp"} for line in lines] == [
        {"event": "Started server process [7]", "level": "info"},
        {
            "event": "Exception in ASGI application",
            "level": "error",
            "error": "RuntimeError",
        },
    ]
    assert all("timestamp" in line for line in lines)
    assert secret not in written.err + written.out
    assert "Traceback" not in written.err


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
