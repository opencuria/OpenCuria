"""Process-wide logging: structlog and the standard library share one handler.

Django calls :func:`configure_logging` once during ``django.setup()`` (the
ASGI server, every ``manage.py`` command and the execution service) with the
``LOGGING`` dictionary built by :func:`logging_settings`. Every record, from
structlog or from the standard library, is rendered by one structlog
``ProcessorFormatter``: JSON lines in production, key-value lines in
development. Tracebacks are always rendered as plain text by
``format_exc_info``, so no renderer ever prints the local variables of a
frame, which may hold secrets.
"""

from __future__ import annotations

import logging
import logging.config
from typing import Literal

import structlog
from django.core.exceptions import ImproperlyConfigured
from structlog.typing import Processor

LogFormat = Literal["json", "console"]

#: Key of the root logger in :func:`logger_levels`.
ROOT_LOGGER = "root"
#: HTTP client internals log URLs and headers; they only report warnings.
QUIET_LOGGERS = ("httpx", "httpcore", "hpack", "h2")
#: Servers install their own text handlers before Django starts (uvicorn's
#: default ``LOGGING_CONFIG``, ``runserver``); their records go to the root
#: handler like every other record, never below ``INFO``.
SERVER_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access", "django.server")


def _shared_processors() -> list[Processor]:
    """Return the processors every record runs before it is rendered."""
    return [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        # Plain traceback text before any renderer: never frame locals.
        structlog.processors.format_exc_info,
    ]


def _renderer(log_format: LogFormat) -> Processor:
    """Return the final processor that turns an event into one line."""
    if log_format == "json":
        return structlog.processors.JSONRenderer()
    return structlog.dev.ConsoleRenderer(
        exception_formatter=structlog.dev.plain_traceback
    )


def processor_formatter(log_format: LogFormat) -> structlog.stdlib.ProcessorFormatter:
    """Return the formatter rendering structlog and standard records alike."""
    return structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=_shared_processors(),
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            _renderer(log_format),
        ],
    )


def _level_name(level: str) -> str:
    """Return the canonical name of *level*; reject unknown names."""
    name = level.strip().upper()
    if name not in logging.getLevelNamesMapping():
        raise ImproperlyConfigured(
            f"DJANGO_LOG_LEVEL must be a logging level name, not {level!r}"
        )
    return name


def _at_least(level: str, floor: str) -> str:
    """Return the more severe of two level names."""
    return max(level, floor, key=logging.getLevelNamesMapping().__getitem__)


def logger_levels(level: str) -> dict[str, str]:
    """Return the level of the root logger and of the loggers with a floor.

    Every logger reports from *level* on (``DJANGO_LOG_LEVEL``). Django's own
    loggers and the server loggers never report below ``INFO``, the HTTP
    client loggers never below ``WARNING``.
    """
    root = _level_name(level)
    return {
        ROOT_LOGGER: root,
        "django": _at_least(root, "INFO"),
        **{name: _at_least(root, "INFO") for name in SERVER_LOGGERS},
        **{name: _at_least(root, "WARNING") for name in QUIET_LOGGERS},
    }


def logging_settings(level: str, log_format: LogFormat) -> dict[str, object]:
    """Return the ``LOGGING`` dictionary for *level* and *log_format*.

    The root logger owns the only handler; named loggers set a level and
    propagate to it. ``dictConfig`` removes the handlers a named logger had.
    """
    levels = logger_levels(level)
    root_level = levels.pop(ROOT_LOGGER)
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "structlog": {"()": processor_formatter, "log_format": log_format},
        },
        "handlers": {
            "console": {"class": "logging.StreamHandler", "formatter": "structlog"},
        },
        "root": {"handlers": ["console"], "level": root_level},
        "loggers": {
            name: {"level": named, "propagate": True} for name, named in levels.items()
        },
    }


def configure_logging(config: dict[str, object]) -> None:
    """Apply *config* and route structlog through it (``LOGGING_CONFIG``)."""
    logging.config.dictConfig(config)
    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            *_shared_processors(),
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        # Module-level loggers resolve the configuration on every call, so
        # reconfiguration and structlog.testing.capture_logs reach them.
        cache_logger_on_first_use=False,
    )
