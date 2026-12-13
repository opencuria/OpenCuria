"""Process-wide logging: structlog and the standard library share one handler.

Django calls :func:`configure_logging` once during ``django.setup()`` (the
ASGI server, every ``manage.py`` command and the execution service) with the
``LOGGING`` dictionary built by :func:`logging_settings`. Every record, from
structlog or from the standard library, is rendered by one structlog
``ProcessorFormatter``: JSON lines in production, key-value lines in
development. Tracebacks are always rendered as plain text by
``format_exc_info``, so no renderer ever prints the local variables of a
frame, which may hold secrets. An event logged with ``secret_safe=True``
(a standard library record: ``extra={"secret_safe": True}``) keeps only the
type names and stack frames of its exception chain: the messages of provider
errors, user input and credentials never reach a log line.
"""

from __future__ import annotations

import logging
import logging.config
import sys
import traceback
from typing import Literal, cast

import structlog
from django.core.exceptions import ImproperlyConfigured
from structlog.typing import EventDict, Processor, WrappedLogger

LogFormat = Literal["json", "console"]
#: What an event's ``exc_info`` may hold (structlog's accepted forms).
ExcInfo = BaseException | tuple[object, object, object] | bool | None

#: Event key marking an event whose exception messages may quote secrets.
MESSAGE_FREE_MARKER = "secret_safe"
_CAUSE = (
    "",
    "The above exception was the direct cause of the following exception:",
    "",
)
_CONTEXT = (
    "",
    "During handling of the above exception, another exception occurred:",
    "",
)
_GROUP_INDENT = "  | "

#: Key of the root logger in :func:`logger_levels`.
ROOT_LOGGER = "root"
#: HTTP client internals log URLs and headers; they only report warnings.
QUIET_LOGGERS = ("httpx", "httpcore", "hpack", "h2")
#: Servers install their own text handlers before Django starts (uvicorn's
#: default ``LOGGING_CONFIG``, ``runserver``); their records go to the root
#: handler like every other record, never below ``INFO``.
SERVER_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access", "django.server")
#: python-socketio and python-engineio servers built with ``logger=False``
#: (``common.realtime``) report errors only and, when their logger has no level
#: yet, add a text handler of their own that prints every record a second time
#: next to the JSON line. A configured level keeps them on the root handler.
REALTIME_LOGGERS = ("engineio.server", "socketio.server")


def _exception(exc_info: ExcInfo) -> BaseException | None:
    """Return the exception an event's ``exc_info`` value names, if any."""
    if isinstance(exc_info, BaseException):
        return exc_info
    if isinstance(exc_info, tuple):
        value = exc_info[1]
        return value if isinstance(value, BaseException) else None
    return sys.exception() if exc_info else None


def _type_name(kind: type[BaseException]) -> str:
    """Return the name a traceback shows for an exception type."""
    if kind.__module__ in {"builtins", "__main__"}:
        return kind.__qualname__
    return f"{kind.__module__}.{kind.__qualname__}"


def _chain(exc: BaseException) -> list[tuple[BaseException, tuple[str, ...]]]:
    """Return *exc* and its causes, oldest first, each with its link lines."""
    chain: list[tuple[BaseException, tuple[str, ...]]] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    link: tuple[str, ...] = ()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        chain.append((current, link))
        if current.__cause__ is not None:
            current, link = current.__cause__, _CAUSE
        elif current.__context__ is not None and not current.__suppress_context__:
            current, link = current.__context__, _CONTEXT
        else:
            current = None
    return chain[::-1]


def _block(exc: BaseException) -> list[str]:
    """Return the frames and the type name of one exception, no message."""
    lines: list[str] = []
    frames = traceback.extract_tb(exc.__traceback__)
    if frames:
        lines.append("Traceback (most recent call last):")
    for frame in frames:
        lines.append(f'  File "{frame.filename}", line {frame.lineno}, in {frame.name}')
        if frame.line:
            lines.append(f"    {frame.line}")
    lines.append(_type_name(type(exc)))
    members: tuple[BaseException, ...] = ()
    if isinstance(exc, BaseExceptionGroup):
        # Every member of a group is a BaseException (the type's bound).
        members = cast("BaseExceptionGroup[BaseException]", exc).exceptions
    for index, member in enumerate(members, start=1):
        lines.append(f"  +-- {index} of {len(members)}")
        lines.extend(_GROUP_INDENT + line for line in _render(member))
    return lines


def _render(exc: BaseException) -> list[str]:
    """Return the lines of *exc*'s chain without messages, notes or locals."""
    lines: list[str] = []
    for member, link in _chain(exc):
        lines.extend(_block(member))
        lines.extend(link)
    return lines


def secret_safe_traceback(exc: BaseException) -> str:
    """Return *exc*'s traceback with type names and frames only.

    Covers the exception and every chained cause, context and exception
    group member; drops every message and note (they may quote provider
    answers, user input or credentials). Frame locals are never captured.
    """
    return "\n".join(_render(exc))


def drop_secret_messages(
    _logger: WrappedLogger, _method: str, event_dict: EventDict
) -> EventDict:
    """Replace a ``secret_safe`` event's exception by its message-free form.

    Runs before ``format_exc_info``; removes the marker in every case.
    """
    marked = bool(event_dict.pop(MESSAGE_FREE_MARKER, False))
    record = event_dict.get("_record")
    if isinstance(record, logging.LogRecord) and getattr(
        record, MESSAGE_FREE_MARKER, False
    ):
        marked = True
    if not marked:
        return event_dict
    exc = _exception(event_dict.pop("exc_info", None))
    if exc is not None:
        event_dict["exception"] = secret_safe_traceback(exc)
    return event_dict


def _shared_processors() -> list[Processor]:
    """Return the processors every record runs before it is rendered."""
    return [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        # Exception messages of secret_safe events never reach a renderer.
        drop_secret_messages,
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
    client loggers never below ``WARNING``, the Socket.IO server loggers never
    below ``ERROR``.
    """
    root = _level_name(level)
    return {
        ROOT_LOGGER: root,
        "django": _at_least(root, "INFO"),
        **{name: _at_least(root, "INFO") for name in SERVER_LOGGERS},
        **{name: _at_least(root, "WARNING") for name in QUIET_LOGGERS},
        **{name: _at_least(root, "ERROR") for name in REALTIME_LOGGERS},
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
