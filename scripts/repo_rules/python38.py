"""What Python 3.8, the oldest guest Python, accepts and provides.

Guests run OpenCuria's guest programs with their system ``python3``; the
oldest supported guest (Ubuntu 20.04) has Python 3.8. The runner's tests
(tests/project/test_guest_python.py) and this package's tree checks (backend
guest programs, the Computer Use native driver) check every such program here.

``python38_violations`` parses a program with the 3.8 grammar and reports what
Python 3.8 lacks at run time: imports and module attributes outside the
verified 3.8 table, builtins newer than 3.8, PEP 585 subscripts and PEP 604
unions outside postponed annotations, and keyword arguments 3.8 rejects.
``ast.parse(feature_version=...)`` is best effort (it accepts parenthesized
``with`` items, relaxed decorators, unparenthesized walrus and star
expressions), so ``python38_grammar_errors`` adds Ruff's Python 3.8 syntax
check. Methods of built-in types (``str.removeprefix``) are beyond both.

``PY38_BUILTINS`` is ``dir(builtins)`` of CPython 3.8 (complete; 3.8 no longer
changes). ``PY38_STDLIB`` maps each standard-library module that guest programs
import to the names they use from it; every entry was checked against CPython
3.8 on Linux. A guest program that needs another module or name fails its check
until the name is checked in the Python 3.8 documentation (or a 3.8
interpreter) and added here.
"""

from __future__ import annotations

import ast
import json
import shutil
import sysconfig
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import TypedDict

from typing_extensions import override

from repo_rules.repository import run_program

OLDEST_GUEST_PYTHON = (3, 8)
#: Debian/Ubuntu packages the Computer Use installer requires (python3-xlib,
#: python3-pil, python3-structlog, python3-gi; the runner's
#: ``_bridges_importable`` probes them) and python3-uno, which the desktop
#: image recipe installs for LibreOffice automation.
GUEST_PACKAGES = frozenset({"Xlib", "PIL", "structlog", "gi", "uno"})


def _names(text: str) -> frozenset[str]:
    return frozenset(text.split())


PY38_BUILTINS = _names(
    "ArithmeticError AssertionError AttributeError BaseException BlockingIOError "
    "BrokenPipeError BufferError BytesWarning ChildProcessError "
    "ConnectionAbortedError ConnectionError ConnectionRefusedError "
    "ConnectionResetError DeprecationWarning EOFError Ellipsis EnvironmentError "
    "Exception False FileExistsError FileNotFoundError FloatingPointError "
    "FutureWarning GeneratorExit IOError ImportError ImportWarning IndentationError "
    "IndexError InterruptedError IsADirectoryError KeyError KeyboardInterrupt "
    "LookupError MemoryError ModuleNotFoundError NameError None NotADirectoryError "
    "NotImplemented NotImplementedError OSError OverflowError "
    "PendingDeprecationWarning PermissionError ProcessLookupError RecursionError "
    "ReferenceError ResourceWarning RuntimeError RuntimeWarning StopAsyncIteration "
    "StopIteration SyntaxError SyntaxWarning SystemError SystemExit TabError "
    "TimeoutError True TypeError UnboundLocalError UnicodeDecodeError "
    "UnicodeEncodeError UnicodeError UnicodeTranslateError UnicodeWarning UserWarning "
    "ValueError Warning ZeroDivisionError __build_class__ __debug__ __doc__ "
    "__import__ __loader__ __name__ __package__ __spec__ abs all any ascii bin bool "
    "breakpoint bytearray bytes callable chr classmethod compile complex copyright "
    "credits delattr dict dir divmod enumerate eval exec exit filter float format "
    "frozenset getattr globals hasattr hash help hex id input int isinstance "
    "issubclass iter len license list locals map max memoryview min next object oct "
    "open ord pow print property quit range repr reversed round set setattr slice "
    "sorted staticmethod str sum super tuple type vars zip"
)

PY38_STDLIB = {
    "__future__": _names("annotations"),
    "_signal": _names(
        "SIGCHLD SIGHUP SIGINT SIGKILL SIGPIPE SIGTERM SIGXFSZ SIG_DFL SIG_IGN "
        "set_wakeup_fd signal"
    ),
    "_socket": _names("AF_UNIX SOCK_STREAM socket"),
    "asyncio": _names(
        "TimeoutError create_subprocess_exec create_task get_running_loop run sleep "
        "start_unix_server subprocess wait_for"
    ),
    "base64": _names("b64decode b64encode"),
    "collections": _names(""),
    "collections.abc": _names("Generator Iterable Sequence"),
    "contextlib": _names("contextmanager suppress"),
    "contextvars": _names("copy_context"),
    "ctypes": _names(
        "CDLL POINTER Structure Union byref c_char_p c_int c_long c_uint c_ulong "
        "c_void_p get_errno"
    ),
    "ctypes.util": _names("find_library"),
    "dataclasses": _names("dataclass field"),
    "errno": _names("EEXIST ENOSYS"),
    "fcntl": _names("FD_CLOEXEC F_SETFD LOCK_EX LOCK_NB LOCK_UN fcntl flock ioctl"),
    "functools": _names("partial"),
    "gzip": _names("open"),
    "hashlib": _names("sha256"),
    "importlib": _names("import_module"),
    "io": _names("BytesIO RawIOBase"),
    "json": _names("dump dumps load loads"),
    "marshal": _names("dump"),
    "math": _names("inf isfinite"),
    "mmap": _names("ACCESS_READ mmap"),
    "os": _names(
        "O_CREAT O_DIRECTORY O_EXCL O_NOFOLLOW O_NONBLOCK O_RDONLY O_RDWR O_WRONLY "
        "POSIX_SPAWN_DUP2 WEXITSTATUS WNOHANG WTERMSIG _exit chdir chmod close dup "
        "dup2 environ execvpe fchmod fdopen fork fsencode fstat fsync "
        "get_inheritable getcwd geteuid getpgid getpid getsid getuid kill killpg "
        "listdir lstat makedirs mkdir open openpty pipe posix_spawn read rename "
        "replace rmdir scandir sep set_blocking setsid stat strerror symlink "
        "ttyname umask unlink urandom waitpid walk write"
    ),
    "os.path": _names(
        "abspath basename commonpath dirname exists expanduser getmtime isdir islink "
        "join lexists normpath realpath relpath"
    ),
    "pathlib": _names("Path"),
    "re": _names("I IGNORECASE compile escape finditer fullmatch search sub"),
    "select": _names("select"),
    "shlex": _names("quote split"),
    "shutil": _names("copyfileobj rmtree which"),
    "signal": _names("SIGKILL SIGTERM SIG_DFL SIG_IGN signal"),
    "socket": _names(
        "AF_UNIX SHUT_WR SOCK_STREAM create_connection gaierror getaddrinfo socket"
    ),
    "sqlite3": _names("connect"),
    "ssl": _names("create_default_context"),
    "stat": _names("S_IMODE S_ISDIR S_ISLNK S_ISREG"),
    "subprocess": _names(
        "DEVNULL PIPE Popen SubprocessError TimeoutExpired check_output run"
    ),
    "sys": _names("argv byteorder executable exit platform stderr stdin stdout"),
    "tarfile": _names("open"),
    "tempfile": _names("TemporaryDirectory TemporaryFile gettempdir mkdtemp mkstemp"),
    "termios": _names("TCSANOW TIOCSCTTY TIOCSWINSZ tcgetattr tcsetattr"),
    "threading": _names("Event Thread"),
    "time": _names("monotonic sleep time"),
    "typing": _names(
        "Any Callable Dict IO NamedTuple Protocol TYPE_CHECKING TypeVar TypedDict"
    ),
    "urllib": _names(""),
    "urllib.parse": _names("quote"),
    "uuid": _names("uuid4"),
}

_MODULE_GLOBALS = frozenset({"__file__"})
_BUILTIN_GENERICS = frozenset({"dict", "frozenset", "list", "set", "tuple", "type"})
_BUILTIN_TYPES = _BUILTIN_GENERICS | {"bool", "bytes", "float", "int", "object", "str"}
_GENERIC_MODULES = frozenset({"collections", "collections.abc"})
#: Methods of built-in and standard-library types newer than Python 3.8, by the
#: version that added them; flagged on any receiver (the AST has no types).
_NEWER_METHODS = {
    "removeprefix": "3.9",
    "removesuffix": "3.9",
    "is_relative_to": "3.9",
    "with_stem": "3.9",
    "bit_count": "3.10",
    "hardlink_to": "3.10",
    "add_note": "3.11",
    "is_junction": "3.12",
    "with_segments": "3.12",
}
_NEWER_KEYWORDS = {
    "zip": frozenset({"strict"}),
    "dataclass": frozenset({"kw_only", "match_args", "slots", "weakref_slot"}),
}


def called_name(func: ast.expr) -> str | None:
    """``f`` for a call of ``f(...)`` or ``x.f(...)``."""
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else None


def python38_violations(
    source: str, local_modules: frozenset[str] = frozenset()
) -> list[str]:
    """Return what the Python 3.8 grammar rejects or Python 3.8 lacks at run time.

    *local_modules* names the sibling modules of a program shipped as several
    files (their imports are checked as programs of their own).
    """
    try:
        tree = ast.parse(source, feature_version=OLDEST_GUEST_PYTHON)
    except SyntaxError as exc:
        return [f"line {exc.lineno}: {exc.msg} (Python 3.8 grammar)"]
    checker = _Python38Checker(tree, local_modules)
    checker.visit(tree)
    return checker.violations


class _RuffLocation(TypedDict):
    row: int


class _RuffDiagnostic(TypedDict):
    code: str | None
    filename: str
    location: _RuffLocation
    message: str


def python38_grammar_errors(
    programs: Mapping[str, str], workdir: Path
) -> dict[str, list[str]]:
    """Syntax the Python 3.8 parser rejects, per program label (Ruff, py38)."""
    labels: dict[str, str] = {}
    for index, (label, source) in enumerate(programs.items()):
        path = workdir / f"program_{index}.py"
        path.write_text(source, encoding="utf-8")
        labels[path.name] = label
    ruff = shutil.which("ruff", path=sysconfig.get_path("scripts")) or shutil.which(
        "ruff"
    )
    if ruff is None:
        message = "the Python 3.8 syntax check needs Ruff (requirements-dev.txt)"
        raise RuntimeError(message)
    options = ["--isolated", "--no-cache", "--exit-zero", "--target-version", "py38"]
    run = run_program(
        [ruff, "check", *options, "--output-format", "json", str(workdir)], workdir
    )
    if run.returncode != 0:
        raise RuntimeError(run.stderr.decode("utf-8", "replace"))
    diagnostics: list[_RuffDiagnostic] = json.loads(run.stdout)
    errors: dict[str, list[str]] = {}
    for diagnostic in diagnostics:
        if diagnostic["code"] == "invalid-syntax":
            label = labels[Path(diagnostic["filename"]).name]
            line = diagnostic["location"]["row"]
            errors.setdefault(label, []).append(f"line {line}: {diagnostic['message']}")
    return errors


def _postponed_annotations(tree: ast.Module) -> bool:
    return any(
        isinstance(node, ast.ImportFrom)
        and node.module == "__future__"
        and any(alias.name == "annotations" for alias in node.names)
        for node in tree.body
    )


def _binders(node: ast.AST) -> Iterator[str]:
    if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
        yield node.id
    elif isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
        yield node.name
    elif isinstance(node, ast.arg):
        yield node.arg
    elif isinstance(node, ast.alias):
        yield (node.asname or node.name).partition(".")[0]
    elif isinstance(node, ast.ExceptHandler) and node.name:
        yield node.name
    elif isinstance(node, ast.Global | ast.Nonlocal):
        yield from node.names


def _dotted(node: ast.expr) -> list[str] | None:
    """``["os", "path", "join"]`` for ``os.path.join``; None for other bases."""
    attributes: list[str] = []
    while isinstance(node, ast.Attribute):
        attributes.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    return [node.id, *reversed(attributes)]


def _packages(module: str) -> list[str]:
    """Return ``["a", "a.b", "a.b.c"]`` for ``a.b.c``."""
    parts = module.split(".")
    return [".".join(parts[: count + 1]) for count in range(len(parts))]


class _Python38Checker(ast.NodeVisitor):
    """Collect run-time uses of what Python 3.8 does not have."""

    def __init__(self, tree: ast.Module, local_modules: frozenset[str]) -> None:
        self.violations: list[str] = []
        self._local = local_modules
        self._postponed = _postponed_annotations(tree)
        self._bound = frozenset(
            name for node in ast.walk(tree) for name in _binders(node)
        )
        self._modules: dict[str, str] = {}
        self._generic_names: set[str] = set()
        self._function_depth = 0

    def _report(self, node: ast.AST, message: str) -> None:
        self.violations.append(f"line {getattr(node, 'lineno', 0)}: {message}")

    def _stdlib_module(self, module: str, node: ast.AST) -> bool:
        if all(package in PY38_STDLIB for package in _packages(module)):
            return True
        if module.partition(".")[0] not in GUEST_PACKAGES | self._local:
            self._report(node, f"module {module} is not verified for Python 3.8")
        return False

    def _import_name(self, module: str, alias: ast.alias, node: ast.AST) -> None:
        local = alias.asname or alias.name
        if f"{module}.{alias.name}" in PY38_STDLIB:
            self._modules[local] = f"{module}.{alias.name}"
            return
        if alias.name not in PY38_STDLIB[module]:
            self._report(node, f"{module}.{alias.name} is not verified for Python 3.8")
        if module in _GENERIC_MODULES:
            self._generic_names.add(local)

    def _owner(self, chain: list[str]) -> tuple[str, str] | None:
        """``("os.path", "join")`` for ``os.path.join``; None for a module."""
        module = self._modules.get(chain[0])
        if module is None:
            return None
        for attribute in chain[1:]:
            if f"{module}.{attribute}" not in PY38_STDLIB:
                return module, attribute
            module = f"{module}.{attribute}"
        return None

    def _builtin(self, node: ast.expr, names: frozenset[str]) -> bool:
        return isinstance(node, ast.Name) and node.id in names - self._bound

    def _generic(self, node: ast.expr) -> bool:
        if isinstance(node, ast.Name):
            generic = self._builtin(node, _BUILTIN_GENERICS)
            return generic or node.id in self._generic_names
        chain = _dotted(node)
        owner = self._owner(chain) if chain is not None else None
        return owner is not None and owner[0] in _GENERIC_MODULES

    def _type_operand(self, node: ast.expr) -> bool:
        if isinstance(node, ast.Constant):
            return node.value is None
        if isinstance(node, ast.Subscript):
            return self._generic(node.value)
        return self._builtin(node, _BUILTIN_TYPES)

    @override
    def visit_If(self, node: ast.If) -> None:
        if (chain := _dotted(node.test)) is not None and chain[-1] == "TYPE_CHECKING":
            for statement in node.orelse:
                self.visit(statement)
            return
        self.generic_visit(node)

    @override
    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if self._stdlib_module(alias.name, node):
                local = alias.asname or alias.name.partition(".")[0]
                self._modules[local] = alias.name if alias.asname else local

    @override
    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level or node.module is None:
            self._report(node, "relative import in a standalone guest program")
            return
        if self._stdlib_module(node.module, node):
            for alias in node.names:
                self._import_name(node.module, alias, node)

    @override
    def visit_Attribute(self, node: ast.Attribute) -> None:
        chain = _dotted(node)
        if chain is None or chain[0] not in self._modules:
            if node.attr in _NEWER_METHODS:
                version = _NEWER_METHODS[node.attr]
                self._report(node, f"method {node.attr} needs Python {version}")
            self.generic_visit(node)
            return
        owner = self._owner(chain)
        if owner is not None and owner[1] not in PY38_STDLIB[owner[0]]:
            self._report(node, f"{'.'.join(owner)} is not verified for Python 3.8")

    @override
    def visit_Name(self, node: ast.Name) -> None:
        if (
            isinstance(node.ctx, ast.Load)
            and node.id not in self._bound
            and node.id not in PY38_BUILTINS
            and node.id not in _MODULE_GLOBALS
        ):
            self._report(node, f"name {node.id} is not a Python 3.8 builtin")

    @override
    def visit_Subscript(self, node: ast.Subscript) -> None:
        if self._generic(node.value):
            self._report(node, "subscripted builtin generic (PEP 585) needs Python 3.9")
        self.generic_visit(node)

    @override
    def visit_BinOp(self, node: ast.BinOp) -> None:
        operands = (node.left, node.right)
        if isinstance(node.op, ast.BitOr) and any(map(self._type_operand, operands)):
            self._report(node, "type union with | (PEP 604) needs Python 3.10")
        self.generic_visit(node)

    @override
    def visit_Call(self, node: ast.Call) -> None:
        newer = _NEWER_KEYWORDS.get(called_name(node.func) or "", frozenset())
        for keyword in node.keywords:
            if keyword.arg in newer:
                self._report(keyword, f"keyword {keyword.arg} is newer than Python 3.8")
        self.generic_visit(node)

    @override
    def visit_arg(self, node: ast.arg) -> None:
        if node.annotation is not None and not self._postponed:
            self.visit(node.annotation)

    @override
    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for decorator in node.decorator_list:
            self.visit(decorator)
        self.visit(node.args)
        if node.returns is not None and not self._postponed:
            self.visit(node.returns)
        self._function_depth += 1
        for statement in node.body:
            self.visit(statement)
        self._function_depth -= 1

    @override
    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.visit_FunctionDef(node)

    @override
    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        # Module and class annotations run unless postponed; local ones never.
        if not self._postponed and not self._function_depth:
            self.visit(node.annotation)
        self.visit(node.target)
        if node.value is not None:
            self.visit(node.value)
