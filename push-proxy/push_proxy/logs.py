"""Log lines of the relay never carry exception text.

Exception messages and tracebacks may carry device tokens (APNs URLs end in
the device token) or provider responses. ``__main__.configure_logging``
reduces every record's exception to its type; ``content_blind_logger`` does
the same for one logger under any configuration, so the request boundary
stays content-blind however the app is served.
"""

from __future__ import annotations

import sys
from typing import cast

import structlog
from structlog.typing import EventDict, FilteringBoundLogger, WrappedLogger


def exception_type_only(
    _logger: WrappedLogger, _method: str, event_dict: EventDict
) -> EventDict:
    """Log an exception as its type name only."""
    exc_info: object = event_dict.pop("exc_info", None)
    if exc_info is True:
        exc_info = sys.exc_info()[1]
    elif isinstance(exc_info, tuple):
        # A standard-library record's (type, value, traceback).
        exc_info = cast("tuple[object, ...]", exc_info)[1]
    if isinstance(exc_info, BaseException):
        event_dict["error"] = type(exc_info).__name__
    return event_dict


def content_blind_logger() -> FilteringBoundLogger:
    """Return a logger that reduces exceptions to their type, then logs as configured."""
    processors = structlog.get_config()["processors"]
    return structlog.wrap_logger(None, processors=[exception_type_only, *processors])
