"""Backend log calls render an exception without its text.

Provider answers, user input and credentials can reach the message of an
exception and of every exception chained to it. The backend's logging
pipeline (``backend/config/settings/logging_setup.py``) renders an event
logged with ``secret_safe=True`` with the type names and stack frames of its
exception chain only. Every module of the backend handles such errors (provider
and engine failures, tool output, prompts, credentials, database values), so
every backend log call that renders an exception - a truthy ``exc_info`` or an
``.exception(event, ...)`` call - passes the literal ``secret_safe=True``. A
call whose full text is needed and cannot carry any of them is listed in
``FULL_TEXT`` (module and event) with that reason; a stale entry fails.
"""

from __future__ import annotations

import ast
from collections.abc import Mapping
from dataclasses import dataclass

#: Production code of the backend; tests, migrations and stubs are not.
SCOPE = ("backend/apps/", "backend/common/", "backend/config/")
_NOT_PRODUCTION = ("/migrations/",)
_LOG_METHODS = frozenset(
    {"debug", "info", "warning", "warn", "error", "exception", "critical", "fatal"}
)
_ADVICE = (
    "renders the exception text, which may quote provider answers, user input "
    "or credentials: pass secret_safe=True (or list it in FULL_TEXT with a reason)"
)


@dataclass(frozen=True)
class FullText:
    """A log call that keeps the exception text, and why that is safe."""

    path: str
    event: str
    reason: str


#: Log calls that keep the full exception text. None today.
FULL_TEXT: tuple[FullText, ...] = ()


def in_scope(path: str) -> bool:
    """Whether *path* is backend production Python code."""
    return (
        path.endswith(".py")
        and path.startswith(SCOPE)
        and not any(part in path for part in _NOT_PRODUCTION)
    )


def _renders_exception(call: ast.Call) -> bool:
    """Whether *call* is a log call that renders an exception."""
    func = call.func
    if not isinstance(func, ast.Attribute) or func.attr not in _LOG_METHODS:
        return False
    if func.attr == "exception":
        # task.exception() and future.exception() take no event.
        return bool(call.args)
    for keyword in call.keywords:
        if keyword.arg == "exc_info":
            value = keyword.value
            return not (isinstance(value, ast.Constant) and not value.value)
    return False


def _marked(call: ast.Call) -> bool:
    """Whether *call* passes the literal ``secret_safe=True``."""
    return any(
        keyword.arg == "secret_safe"
        and isinstance(keyword.value, ast.Constant)
        and keyword.value.value is True
        for keyword in call.keywords
    )


def _event(call: ast.Call) -> str:
    """Return the event name of a log call, ``<dynamic>`` if not a literal."""
    if call.args:
        first = call.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            return first.value
    return "<dynamic>"


def unsafe_calls(path: str, text: str) -> list[tuple[int, str]]:
    """Return line and event of every unmarked exception-rendering log call."""
    try:
        tree = ast.parse(text, filename=path)
    except SyntaxError:
        return []
    return sorted(
        (node.lineno, _event(node))
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and _renders_exception(node) and not _marked(node)
    )


def log_problems(
    texts: Mapping[str, str | None], full_text: tuple[FullText, ...] = FULL_TEXT
) -> list[str]:
    """Return every unsafe log call and every stale ``FULL_TEXT`` entry."""
    allowed = {(entry.path, entry.event) for entry in full_text}
    used: set[tuple[str, str]] = set()
    problems: list[str] = []
    for path, text in sorted(texts.items()):
        if text is None or not in_scope(path):
            continue
        for line, event in unsafe_calls(path, text):
            if (path, event) in allowed:
                used.add((path, event))
            else:
                problems.append(f"{path}:{line}: {event} {_ADVICE}")
    for entry in full_text:
        if (entry.path, entry.event) not in used:
            problems.append(
                f"FULL_TEXT entry {entry.path} {entry.event} matches no log call"
            )
        if not entry.reason.strip():
            problems.append(f"FULL_TEXT entry {entry.path} {entry.event} has no reason")
    return problems
