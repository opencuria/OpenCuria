"""Backend log calls render an exception without its text.

Provider answers, user input and credentials can reach the message of an
exception and of every exception chained to it. The backend's logging
pipeline (``backend/config/settings/logging_setup.py``) renders an event
logged with ``secret_safe=True`` with the type names and stack frames of its
exception chain only. Every module of the backend handles such errors (provider
and engine failures, tool output, prompts, credentials, database values), so

- every backend log call that renders an exception - a truthy ``exc_info`` or
  an ``.exception(event, ...)`` call - passes the literal ``secret_safe=True``;
- no log call puts an exception's text into the event or a field: not
  ``str(exc)``, ``repr(exc)``, an f-string or ``%`` argument with ``exc``,
  ``exc.args``, a helper called with ``exc`` (such as "type and first line")
  or ``exc`` itself. ``type(exc).__name__``, ``exc_info=exc``, the
  attributes in ``SAFE_ATTRIBUTES``, pydantic's ``exc.errors(...,
  include_input=False)`` and the functions in ``SAFE_FUNCTIONS`` stay allowed.

An exception is a name bound by ``except ... as name`` (in its handler), a
parameter or annotated variable whose annotation names an ``*Error`` or
``*Exception`` type, a variable assigned from ``.exception()``, or a variable
assigned from an expression that renders an exception's text. Exceptions
whose handler or annotation names only types of ``OWN_MESSAGES`` (and their
subclasses in the backend) carry messages we write ourselves and may be logged
with their text. A call whose full text is needed is listed in ``FULL_TEXT``
(module and event) with that reason; a stale entry fails.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

#: Production code of the backend; tests, migrations and stubs are not.
SCOPE = ("backend/apps/", "backend/common/", "backend/config/")
_NOT_PRODUCTION = ("/migrations/",)
_LOG_METHODS = frozenset(
    {"debug", "info", "warning", "warn", "error", "exception", "critical", "fatal"}
)
#: structlog methods that bind fields every later event of the logger carries.
_BIND_METHODS = frozenset({"bind", "new"})
_ADVICE = (
    "renders the exception text, which may quote provider answers, user input "
    "or credentials: pass secret_safe=True (or list it in FULL_TEXT with a reason)"
)
_FIELD_ADVICE = (
    "which may quote provider answers, user input or credentials: log "
    "error_type=type({name}).__name__, or exc_info={name} with secret_safe=True "
    "(or list it in FULL_TEXT with a reason)"
)
#: Annotation names that make a parameter or variable an exception.
_EXCEPTION_TYPE = re.compile(r"(Error|Exception|ExceptionGroup)$")
#: Keyword arguments of a log call that the exc_info rule covers.
_EXC_INFO_KEYWORDS = frozenset({"exc_info", "secret_safe"})


@dataclass(frozen=True)
class FullText:
    """A log call that keeps the exception text, and why that is safe."""

    path: str
    event: str
    reason: str


@dataclass(frozen=True)
class Declared:
    """A class or function of the backend the rule trusts, and why."""

    name: str
    path: str
    reason: str


#: Log calls that keep the full exception text. None today.
FULL_TEXT: tuple[FullText, ...] = ()

#: Exception types whose text may be logged, with every backend subclass.
OWN_MESSAGES: tuple[Declared, ...] = (
    Declared(
        "ServiceError",
        "backend/common/exceptions.py",
        "service errors are API answers: their messages go to the same user who "
        "caused them (some quote runner or provider text, e.g. a failed git "
        "operation), so logging them shows nothing that user was not shown",
    ),
)

#: Exception attributes a log field may carry: values our code sets, no text.
SAFE_ATTRIBUTES: Mapping[str, str] = {
    "__class__": "the exception's type",
    "code": (
        "ServiceError and OAuth error codes: a fixed identifier chosen by the "
        "raising code"
    ),
    "event": "stdio framing errors: the fixed event name of the framing check",
    "provider": "provider errors: the provider name the adapter sets",
    "safe_error": "redacted run errors: the text that was already redacted",
    "status_code": "provider and HTTP errors: the numeric HTTP status",
}

#: Functions that take an exception and return nothing of its text.
SAFE_FUNCTIONS: tuple[Declared, ...] = (
    Declared(
        "retry_delay",
        "backend/apps/harness/providers/retry.py",
        "returns the backoff in seconds (a number read from the error's status)",
    ),
)


def in_scope(path: str) -> bool:
    """Whether *path* is backend production Python code."""
    return (
        path.endswith(".py")
        and path.startswith(SCOPE)
        and not any(part in path for part in _NOT_PRODUCTION)
    )


def _binds_fields(call: ast.Call) -> bool:
    """Whether *call* binds fields to a logger (``log.bind(...)``, ``new``)."""
    func = call.func
    return isinstance(func, ast.Attribute) and func.attr in _BIND_METHODS


def _is_log_call(call: ast.Call) -> bool:
    """Whether *call* is a logger method call with an event."""
    func = call.func
    if not isinstance(func, ast.Attribute) or func.attr not in _LOG_METHODS:
        return False
    # task.exception() and future.exception() take no event.
    return func.attr != "exception" or bool(call.args)


def _renders_exception(call: ast.Call) -> bool:
    """Whether *call* is a log call that renders an exception."""
    if not _is_log_call(call):
        return False
    if isinstance(call.func, ast.Attribute) and call.func.attr == "exception":
        return True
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


def _parse(path: str, text: str) -> ast.Module | None:
    try:
        return ast.parse(text, filename=path)
    except SyntaxError:
        return None


def unsafe_calls(path: str, text: str) -> list[tuple[int, str]]:
    """Return line and event of every unmarked exception-rendering log call."""
    tree = _parse(path, text)
    if tree is None:
        return []
    return sorted(
        (node.lineno, _event(node))
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and _renders_exception(node) and not _marked(node)
    )


def _type_names(node: ast.expr | None) -> list[str]:
    """Return the class names an ``except`` clause or annotation names."""
    if node is None:
        return ["BaseException"]
    names: list[str] = []
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name):
            names.append(sub.id)
        elif isinstance(sub, ast.Attribute):
            names.append(sub.attr)
    return names


def _exception_annotation(
    annotation: ast.expr | None, own: frozenset[str]
) -> bool | None:
    """Whether an annotated exception's text is own; None if no exception type."""
    if annotation is None:
        return None
    names = [name for name in _type_names(annotation) if _EXCEPTION_TYPE.search(name)]
    if not names:
        return None
    return all(name in own for name in names)


def _function_exceptions(
    function: ast.FunctionDef | ast.AsyncFunctionDef, own: frozenset[str]
) -> dict[str, bool]:
    """Map the exception names a function binds to whether their text is own."""
    found: dict[str, bool] = {}
    arguments = function.args
    for argument in (
        *arguments.posonlyargs,
        *arguments.args,
        *arguments.kwonlyargs,
        *(a for a in (arguments.vararg, arguments.kwarg) if a is not None),
    ):
        kind = _exception_annotation(argument.annotation, own)
        if kind is not None:
            found[argument.arg] = kind
    for node in ast.walk(function):
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            kind = _exception_annotation(node.annotation, own)
            if kind is not None:
                found[node.target.id] = kind
        elif (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Attribute)
            and node.value.func.attr == "exception"
        ):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    found[target.id] = False
    return found


def _keyword_false(call: ast.Call, name: str) -> bool:
    """Whether *call* passes the literal ``name=False``."""
    return any(
        keyword.arg == name
        and isinstance(keyword.value, ast.Constant)
        and keyword.value.value is False
        for keyword in call.keywords
    )


def _called_name(call: ast.Call) -> str:
    """Return the name of the function *call* calls (last attribute part)."""
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else ""


def _safe_attribute(
    attribute: ast.Attribute, parents: Mapping[ast.AST, ast.AST]
) -> bool:
    """Whether reading *attribute* of an exception renders none of its text."""
    if attribute.attr in SAFE_ATTRIBUTES:
        return True
    # pydantic's ValidationError.errors() without the offending input.
    call = parents.get(attribute)
    return (
        attribute.attr == "errors"
        and isinstance(call, ast.Call)
        and call.func is attribute
        and _keyword_false(call, "include_input")
    )


def _safe_first_argument(name: ast.Name, call: ast.Call) -> bool:
    """Whether ``type``, ``isinstance`` or a safe ``getattr`` reads *name*."""
    if not call.args or call.args[0] is not name:
        return False
    called = _called_name(call)
    if called in {"type", "isinstance"}:
        return True
    attribute = call.args[1] if len(call.args) > 1 else None
    return (
        called == "getattr"
        and isinstance(attribute, ast.Constant)
        and isinstance(attribute.value, str)
        and attribute.value in SAFE_ATTRIBUTES
    )


def _safe_use(
    name: ast.Name, parents: Mapping[ast.AST, ast.AST], safe_functions: frozenset[str]
) -> bool:
    """Whether *name* (an exception) is used without rendering its text."""
    parent = parents.get(name)
    if isinstance(parent, ast.Attribute):
        return _safe_attribute(parent, parents)
    call = parents.get(parent) if isinstance(parent, ast.keyword) else parent
    if not isinstance(call, ast.Call) or call.func is name:
        return False
    return _called_name(call) in safe_functions or _safe_first_argument(name, call)


def _gathers_exceptions(value: ast.expr) -> bool:
    """Whether *value* is ``[await] gather(..., return_exceptions=True)``."""
    if isinstance(value, ast.Await):
        value = value.value
    return (
        isinstance(value, ast.Call)
        and _called_name(value) == "gather"
        and any(
            keyword.arg == "return_exceptions"
            and not (
                isinstance(keyword.value, ast.Constant) and not keyword.value.value
            )
            for keyword in value.keywords
        )
    )


def _parents(node: ast.AST) -> dict[ast.AST, ast.AST]:
    """Map every node below *node* to its parent."""
    return {
        child: parent
        for parent in ast.walk(node)
        for child in ast.iter_child_nodes(parent)
    }


@dataclass
class _FieldVisitor(ast.NodeVisitor):
    """Collect log calls that put the text of an exception into a field.

    ``scopes`` maps exception names to whether their text is own; a variable
    assigned from an exception's text (``message = str(exc)``, a helper
    called with ``exc``) joins its function's scope as an exception.
    """

    own: frozenset[str]
    safe_functions: frozenset[str]
    scopes: list[dict[str, bool]] = field(default_factory=lambda: [{}])
    functions: list[dict[str, bool]] = field(default_factory=lambda: [{}])
    found: list[tuple[int, str, str, str]] = field(
        default_factory=list[tuple[int, str, str, str]]
    )

    def _foreign(self, name: str) -> bool:
        """Whether *name* is an exception whose text is not own."""
        for scope in reversed(self.scopes):
            if name in scope:
                return not scope[name]
        return False

    def _leaks(self, expression: ast.AST) -> list[str]:
        """Return the foreign exception names whose text *expression* renders."""
        parents = _parents(expression)
        return [
            node.id
            for node in ast.walk(expression)
            if isinstance(node, ast.Name)
            and isinstance(node.ctx, ast.Load)
            and self._foreign(node.id)
            and not _safe_use(node, parents, self.safe_functions)
        ]

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        scope = _function_exceptions(node, self.own)
        self.scopes.append(scope)
        self.functions.append(scope)
        self.generic_visit(node)
        self.functions.pop()
        self.scopes.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._function(node)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name is None:
            self.generic_visit(node)
            return
        types = _type_names(node.type)
        self.scopes.append({node.name: all(name in self.own for name in types)})
        self.generic_visit(node)
        self.scopes.pop()

    def _taint(self, target: ast.expr, value: ast.expr | None) -> None:
        """Mark the names *target* binds from *value* as foreign exceptions.

        A tuple target takes the taint of its counterpart when *value* is a
        tuple of the same length, else of the whole value.
        """
        if isinstance(target, (ast.Tuple, ast.List)):
            parts = value.elts if isinstance(value, (ast.Tuple, ast.List)) else []
            pairs = (
                zip(target.elts, parts, strict=True)
                if len(parts) == len(target.elts)
                else ((element, value) for element in target.elts)
            )
            for element, part in pairs:
                self._taint(element, part)
        elif isinstance(target, ast.Starred):
            self._taint(target.value, value)
        elif (
            isinstance(target, ast.Name)
            and value is not None
            and (self._leaks(value) or _gathers_exceptions(value))
        ):
            self.functions[-1][target.id] = False

    def visit_Assign(self, node: ast.Assign) -> None:
        self.generic_visit(node)
        for target in node.targets:
            self._taint(target, node.value)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.generic_visit(node)
        self._taint(node.target, node.value)

    def _loop(self, node: ast.For | ast.AsyncFor) -> None:
        """Items of a foreign collection (an exception group's, gather's results)."""
        self.visit(node.iter)
        if self._leaks(node.iter):
            self._taint_all(node.target)
        for statement in [*node.body, *node.orelse]:
            self.visit(statement)

    def _taint_all(self, target: ast.expr) -> None:
        for name in ast.walk(target):
            if isinstance(name, ast.Name):
                self.functions[-1][name.id] = False

    def visit_For(self, node: ast.For) -> None:
        self._loop(node)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self._loop(node)

    def visit_comprehension(self, node: ast.comprehension) -> None:
        self.generic_visit(node)
        if self._leaks(node.iter):
            self._taint_all(node.target)

    def visit_Call(self, node: ast.Call) -> None:
        if _is_log_call(node) or _binds_fields(node):
            self._check(node)
        self.generic_visit(node)

    def _check(self, call: ast.Call) -> None:
        fields: list[tuple[str, ast.expr]] = [
            ("the event" if index == 0 else f"argument {index}", argument)
            for index, argument in enumerate(call.args)
        ]
        fields += [
            (keyword.arg or "**", keyword.value)
            for keyword in call.keywords
            if keyword.arg not in _EXC_INFO_KEYWORDS
        ]
        for label, value in fields:
            leaks = self._leaks(value)
            if leaks:
                self.found.append((call.lineno, _event(call), label, leaks[0]))


def own_message_types(
    texts: Mapping[str, str | None], roots: Iterable[str]
) -> frozenset[str]:
    """Return the class names *roots* and their subclasses in backend code.

    A class name defined more than once counts only if every definition
    derives from an own-message type.
    """
    definitions: dict[str, list[list[str]]] = {}
    for path, text in texts.items():
        if text is None or not in_scope(path):
            continue
        tree = _parse(path, text)
        if tree is None:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                bases = [name for base in node.bases for name in _type_names(base)]
                definitions.setdefault(node.name, []).append(bases)
    own = set(roots)
    changed = True
    while changed:
        derived = {
            name
            for name, bases in definitions.items()
            if all(any(base in own for base in each) for each in bases)
        }
        changed = not derived <= own
        own |= derived
    return frozenset(own)


def field_leaks(
    path: str,
    text: str,
    own: frozenset[str] = frozenset(),
    safe_functions: frozenset[str] = frozenset(),
) -> list[tuple[int, str, str, str]]:
    """Return line, event, field and name of every exception text in a log call."""
    tree = _parse(path, text)
    if tree is None:
        return []
    visitor = _FieldVisitor(own, safe_functions)
    visitor.visit(tree)
    return sorted(visitor.found)


def _declared_problems(
    texts: Mapping[str, str | None],
    label: str,
    entries: Iterable[Declared],
    kinds: tuple[type[ast.AST], ...],
) -> list[str]:
    """Return every entry not defined (as one of *kinds*) at its path or unreasoned."""
    problems: list[str] = []
    for entry in entries:
        text = texts.get(entry.path)
        tree = _parse(entry.path, text) if text is not None else None
        defined = tree is not None and any(
            isinstance(node, kinds) and getattr(node, "name", None) == entry.name
            for node in ast.walk(tree)
        )
        if not defined:
            problems.append(
                f"{label} entry {entry.name} is not defined in {entry.path}"
            )
        if not entry.reason.strip():
            problems.append(f"{label} entry {entry.name} has no reason")
    return problems


def log_problems(
    texts: Mapping[str, str | None],
    full_text: tuple[FullText, ...] = FULL_TEXT,
    own_messages: tuple[Declared, ...] = OWN_MESSAGES,
    safe_functions: tuple[Declared, ...] = SAFE_FUNCTIONS,
) -> list[str]:
    """Return every unsafe log call and every stale or unreasoned entry."""
    allowed = {(entry.path, entry.event) for entry in full_text}
    own = own_message_types(texts, (entry.name for entry in own_messages))
    safe = frozenset(entry.name for entry in safe_functions)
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
        for line, event, label, name in field_leaks(path, text, own, safe):
            if (path, event) in allowed:
                used.add((path, event))
            else:
                advice = _FIELD_ADVICE.format(name=name)
                problems.append(
                    f"{path}:{line}: {event} logs the text of exception "
                    f"'{name}' in {label}, {advice}"
                )
    for entry in full_text:
        if (entry.path, entry.event) not in used:
            problems.append(
                f"FULL_TEXT entry {entry.path} {entry.event} matches no log call"
            )
        if not entry.reason.strip():
            problems.append(f"FULL_TEXT entry {entry.path} {entry.event} has no reason")
    problems += _declared_problems(texts, "OWN_MESSAGES", own_messages, (ast.ClassDef,))
    problems += _declared_problems(
        texts,
        "SAFE_FUNCTIONS",
        safe_functions,
        (ast.FunctionDef, ast.AsyncFunctionDef),
    )
    return problems
