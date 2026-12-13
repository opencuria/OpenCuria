"""One structlog configuration for every backend process, without frame locals."""

from __future__ import annotations

import json
import secrets

import pytest
from cryptography.fernet import Fernet
from django.core.exceptions import ImproperlyConfigured

from config.settings.logging_setup import (
    QUIET_LOGGERS,
    REALTIME_LOGGERS,
    ROOT_LOGGER,
    SERVER_LOGGERS,
    logger_levels,
)
from tests.config.interpreter_fixtures import run_python

#: Held only by a local variable of the failing frame in the probe.
LOCAL_SECRET = secrets.token_hex(16)
PRODUCTION_ENV = {
    "DJANGO_SETTINGS_MODULE": "config.settings.production",
    "DJANGO_SECRET_KEY": secrets.token_urlsafe(48),
    "CREDENTIAL_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    "MCP_OAUTH_CALLBACK_URL": "https://cp.example.com/api/v1/mcp-oauth/callback/",
    "MCP_OAUTH_FRONTEND_RETURN_URL": "https://cp.example.com/",
}
DEVELOPMENT_ENV = {"DJANGO_SETTINGS_MODULE": "config.settings.development"}

#: Starts Django like the ASGI server, manage.py and the execution service do,
#: then logs through structlog and the standard library.
PROBE = """
import logging
import os

import django
import structlog

django.setup()
log = structlog.get_logger("apps.logging_probe")


def fail():
    local_secret = os.environ["PROBE_SECRET"]
    raise RuntimeError(f"failed after {len(local_secret)} characters")


structlog.contextvars.bind_contextvars(workspace_id="ws-probe")
log.debug("probe_debug")
log.info("probe_info")
try:
    fail()
except RuntimeError:
    log.exception("probe_failure")
logging.getLogger("httpx").info("probe_httpx_info")
logging.getLogger("httpx").warning("probe_httpx_warning")
logging.getLogger("django.request").error("probe_django_error", exc_info=True)
"""


#: Starts like ``entrypoint.sh``: uvicorn installs its own text handlers when
#: it reads its configuration, then imports the application (Django setup).
SERVER_PROBE = """
import logging

import django
import uvicorn

uvicorn.Config("config.asgi:application")
django.setup()
logging.getLogger("uvicorn.error").info("probe_uvicorn_started")
logging.getLogger("uvicorn.error").debug("probe_uvicorn_debug")
logging.getLogger("uvicorn.access").info(
    '%s - "%s %s HTTP/%s" %d', "10.0.0.1:5000", "GET", "/api/v1/health/", "1.1", 200
)
"""
ACCESS_LINE = '10.0.0.1:5000 - "GET /api/v1/health/ HTTP/1.1" 200'

#: Builds the backend's Socket.IO server like the ASGI application does, then
#: logs through the loggers of python-engineio and python-socketio.
REALTIME_PROBE = """
import logging

import django

django.setup()
from common.realtime import get_sio_server

get_sio_server()
logging.getLogger("engineio.server").error("probe_engineio_error")
logging.getLogger("socketio.server").error("probe_socketio_error")
logging.getLogger("engineio.server").warning("probe_engineio_warning")
"""


def _probe(env: dict[str, str], code: str = PROBE, **extra: str) -> str:
    """Run *code* in a fresh interpreter; return what it logged."""
    result = run_python(code, PROBE_SECRET=LOCAL_SECRET, **env, **extra)
    assert result.returncode == 0, result.stderr
    assert not result.stdout
    return result.stderr


def _json_events(output: str) -> dict[str, dict[str, object]]:
    """Parse JSON lines (every line must be one) keyed by event name."""
    records = [json.loads(line) for line in output.splitlines()]
    return {str(record["event"]): record for record in records}


def test_production_logs_json_lines_with_plain_tracebacks() -> None:
    output = _probe(PRODUCTION_ENV)

    events = _json_events(output)
    assert LOCAL_SECRET not in output
    assert events["probe_info"]["workspace_id"] == "ws-probe"
    failure = events["probe_failure"]
    assert failure["level"] == "error"
    assert failure["logger"] == "apps.logging_probe"
    assert str(failure["exception"]).startswith("Traceback (most recent call last)")
    assert "RuntimeError: failed after 32 characters" in str(failure["exception"])
    assert events["probe_django_error"]["level"] == "error"
    assert "probe_httpx_warning" in events


def test_production_filters_by_the_configured_level() -> None:
    at_info = _json_events(_probe(PRODUCTION_ENV))
    at_debug = _json_events(_probe(PRODUCTION_ENV, DJANGO_LOG_LEVEL="debug"))
    at_error = _json_events(_probe(PRODUCTION_ENV, DJANGO_LOG_LEVEL="ERROR"))

    assert "probe_debug" not in at_info
    assert "probe_debug" in at_debug
    assert "probe_httpx_info" not in at_debug
    assert set(at_error) == {"probe_failure", "probe_django_error"}


def test_production_renders_the_server_logs_as_json_lines() -> None:
    events = _json_events(_probe(PRODUCTION_ENV, SERVER_PROBE))

    assert events["probe_uvicorn_started"]["logger"] == "uvicorn.error"
    assert events[ACCESS_LINE]["logger"] == "uvicorn.access"
    assert events[ACCESS_LINE]["level"] == "info"
    assert "probe_uvicorn_debug" not in events


def test_production_filters_the_server_logs_by_the_configured_level() -> None:
    at_warning = _probe(PRODUCTION_ENV, SERVER_PROBE, DJANGO_LOG_LEVEL="WARNING")

    assert not at_warning


def test_production_renders_the_socketio_logs_once_as_json_lines() -> None:
    output = _probe(PRODUCTION_ENV, REALTIME_PROBE)

    events = _json_events(output)
    assert len(output.splitlines()) == len(events) == 2
    assert events["probe_engineio_error"]["logger"] == "engineio.server"
    assert events["probe_socketio_error"]["logger"] == "socketio.server"


def test_development_renders_the_server_logs_like_every_other_line() -> None:
    output = _probe(DEVELOPMENT_ENV, SERVER_PROBE)

    started, access = output.splitlines()
    assert "probe_uvicorn_started" in started
    assert "uvicorn.error" in started
    assert ACCESS_LINE in access
    assert "uvicorn.access" in access
    # uvicorn's own formatter starts its lines with the padded level name.
    assert "INFO:" not in output


def test_development_logs_console_lines_without_frame_locals() -> None:
    output = _probe(DEVELOPMENT_ENV)

    assert LOCAL_SECRET not in output
    assert "probe_failure" in output
    assert "Traceback (most recent call last)" in output
    assert "RuntimeError: failed after 32 characters" in output
    assert "probe_debug" not in output
    assert "probe_httpx_info" not in output


@pytest.mark.parametrize(
    ("level", "root", "django", "http_clients", "realtime"),
    [
        ("DEBUG", "DEBUG", "INFO", "WARNING", "ERROR"),
        (" info ", "INFO", "INFO", "WARNING", "ERROR"),
        ("warning", "WARNING", "WARNING", "WARNING", "ERROR"),
        ("CRITICAL", "CRITICAL", "CRITICAL", "CRITICAL", "CRITICAL"),
    ],
)
def test_named_loggers_never_report_below_their_floor(
    level: str, root: str, django: str, http_clients: str, realtime: str
) -> None:
    assert logger_levels(level) == {
        ROOT_LOGGER: root,
        "django": django,
        **dict.fromkeys(SERVER_LOGGERS, django),
        **dict.fromkeys(QUIET_LOGGERS, http_clients),
        **dict.fromkeys(REALTIME_LOGGERS, realtime),
    }


def test_unknown_level_names_are_rejected() -> None:
    with pytest.raises(ImproperlyConfigured, match="DJANGO_LOG_LEVEL"):
        logger_levels("verbose")
