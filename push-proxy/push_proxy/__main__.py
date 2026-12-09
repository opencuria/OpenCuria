"""Run the proxy: `python -m push_proxy` (behind a TLS reverse proxy)."""

from __future__ import annotations

import logging
import os
import sys
from typing import cast

import structlog
import uvicorn
from structlog.typing import EventDict, Processor, WrappedLogger

from push_proxy.app import create_app_from_env


def exception_type_only(
    _logger: WrappedLogger, _method: str, event_dict: EventDict
) -> EventDict:
    """Log an exception as its type name only.

    Exception messages and tracebacks may carry device tokens or provider
    responses; the relay's logs never do.
    """
    exc_info: object = event_dict.pop("exc_info", None)
    if exc_info is True:
        exc_info = sys.exc_info()[1]
    elif isinstance(exc_info, tuple):
        # A standard-library record's (type, value, traceback).
        exc_info = cast("tuple[object, ...]", exc_info)[1]
    if isinstance(exc_info, BaseException):
        event_dict["error"] = type(exc_info).__name__
    return event_dict


#: Uvicorn's loggers. ``main`` passes no log config, so they keep no handlers
#: of their own and their records reach the root logger's JSON handler.
SERVER_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")


def _remove_handlers(logger: logging.Logger) -> None:
    """Detach every handler *logger* has of its own."""
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)


def configure_logging(level: int) -> None:
    """Log JSON lines at *level* and above, without request data or exception text.

    Records of standard-library loggers (Uvicorn's lifecycle lines and the
    tracebacks of failed requests) go through the same processors as the
    proxy's own events.
    """
    shared: list[Processor] = [
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        exception_type_only,
    ]
    handler = logging.StreamHandler()
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=shared,
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.processors.JSONRenderer(),
            ],
        )
    )
    root = logging.getLogger()
    _remove_handlers(root)
    root.addHandler(handler)
    root.setLevel(level)
    for name in SERVER_LOGGERS:
        server = logging.getLogger(name)
        _remove_handlers(server)
        server.propagate = True
    # Provider URLs contain device tokens: never log HTTP client internals.
    for name in ("httpx", "httpcore", "hpack", "h2"):
        logging.getLogger(name).setLevel(logging.WARNING)
    structlog.configure(
        processors=[*shared, structlog.processors.JSONRenderer()],
        wrapper_class=structlog.make_filtering_bound_logger(level),
    )


def main() -> None:
    """Serve on PORT; the app reads X-Forwarded-For from FORWARDED_ALLOW_IPS only."""
    level = getattr(logging, os.environ.get("LOG_LEVEL", "INFO").upper(), logging.INFO)
    configure_logging(level)
    uvicorn.run(
        create_app_from_env,
        factory=True,
        # The image listens on every interface (HOST in the Dockerfile).
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8080")),
        # Uvicorn would take the first X-Forwarded-For entry from trusted
        # peers, which the client chooses; the app takes the last one.
        proxy_headers=False,
        # Excess connections get 503 instead of exhausting memory.
        limit_concurrency=1000,
        access_log=False,
        server_header=False,
        log_level=logging.getLevelName(level).lower(),
        # configure_logging owns the handlers; Uvicorn's default config would
        # add plain-text ones that print exception text.
        log_config=None,
    )


if __name__ == "__main__":
    main()
