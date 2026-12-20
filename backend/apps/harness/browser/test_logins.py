"""Test logins: accounts of the user's own app on its local dev server.

A repository keeps them in :data:`TEST_LOGINS_FILE` (JSON, version 1), next to
the seeds that create them, so every workspace with the repository has the
same logins. They are test data, not secrets: the agent writes the file, the
user sees and copies the passwords, and both fill them only into local
origins of the workspace (``http(s)://localhost:<port>`` or ``127.0.0.1``,
and the web preview of that port). Invalid entries are skipped and reported.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast
from urllib.parse import urlsplit

#: Where a repository keeps its test logins, relative to its root.
TEST_LOGINS_FILE = ".opencuria/test-logins.json"
#: The largest file read; bigger files are reported, not parsed.
MAX_FILE_BYTES = 64 * 1024
#: Most logins one file may list.
MAX_LOGINS = 100
#: Longest name, user name, password or note.
_MAX_FIELD = 1024
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1"})
_DEFAULT_PORTS = {"http": 80, "https": 443}
_EXAMPLE = "http://localhost:5173"
#: Errors shown per file at most (the rest is counted).
MAX_ERRORS = 10


@dataclass(frozen=True)
class TestLogin:
    """One test account of the app on a local origin."""

    __test__ = False  # Not a pytest test class.

    name: str
    #: ``http(s)://localhost:<port>`` or ``127.0.0.1`` with an explicit port.
    origin: str
    username: str
    password: str
    note: str = ""


@dataclass(frozen=True)
class TestLoginFile:
    """The test logins of one repository and what was wrong with its file."""

    __test__ = False  # Not a pytest test class.

    #: Root of the repository (or the working directory without one).
    root: str
    logins: tuple[TestLogin, ...] = ()
    errors: tuple[str, ...] = ()
    #: Whether the file exists.
    present: bool = False

    @property
    def path(self) -> str:
        """The file's absolute path in the workspace."""
        return f"{self.root.rstrip('/')}/{TEST_LOGINS_FILE}"

    @property
    def valid(self) -> bool:
        """Whether the file exists and every entry is valid."""
        return self.present and not self.errors

    def matching(self, origin: str) -> tuple[TestLogin, ...]:
        """Return the logins for the local *origin* (none for other origins)."""
        return tuple(login for login in self.logins if same_local_origin(login, origin))


def _scheme_host_port(raw: str) -> tuple[str, str, int, bool] | None:
    """Split an http(s) origin into scheme, host, port and whether it named one."""
    try:
        parts = urlsplit(raw.strip())
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if scheme not in _DEFAULT_PORTS or not host:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        return None
    return scheme, host, port or _DEFAULT_PORTS[scheme], port is not None


def local_origin(raw: str) -> str:
    """Return the normalized local origin ``scheme://host:port`` of *raw*.

    Raises:
        ValueError: *raw* is no http(s) origin of localhost or 127.0.0.1
            with a port.
    """
    parsed = _scheme_host_port(raw)
    if parsed is None or parsed[1] not in _LOCAL_HOSTS:
        raise ValueError(f"origin must be a local origin like {_EXAMPLE}")
    scheme, host, port, explicit = parsed
    if not explicit:
        raise ValueError(f"origin needs a port, e.g. {_EXAMPLE}")
    return f"{scheme}://{host}:{port}"


def is_local_origin(origin: str) -> bool:
    """Whether a page's *origin* is a local origin of the workspace."""
    parsed = _scheme_host_port(origin)
    return parsed is not None and parsed[1] in _LOCAL_HOSTS


def local_port(origin: str) -> int | None:
    """Return the port of a local *origin*, else None."""
    parsed = _scheme_host_port(origin)
    return parsed[2] if parsed is not None and parsed[1] in _LOCAL_HOSTS else None


def same_local_origin(login: TestLogin, origin: str) -> bool:
    """Whether *login* belongs on *origin*: same scheme and port, both local.

    ``localhost`` and ``127.0.0.1`` name the same machine, so either matches.
    """
    page = _scheme_host_port(origin)
    own = _scheme_host_port(login.origin)
    if page is None or own is None or page[1] not in _LOCAL_HOSTS:
        return False
    return own[1] in _LOCAL_HOSTS and (page[0], page[2]) == (own[0], own[2])


def preview_origin(port: int) -> str:
    """Return the local origin a web preview of workspace *port* stands for."""
    return f"http://localhost:{port}"


def _text(entry: Mapping[str, object], key: str, *, required: bool) -> str:
    value = entry.get(key)
    if value is None and not required:
        return ""
    if value is None or (required and isinstance(value, str) and not value.strip()):
        raise ValueError(f"{key} is missing")
    if not isinstance(value, str):
        raise TypeError(f"{key} must be text")
    if len(value) > _MAX_FIELD:
        raise ValueError(f"{key} is too long")
    return value


def _login(entry: object) -> TestLogin:
    if not isinstance(entry, dict):
        raise TypeError("must be an object")
    fields = cast("dict[str, object]", entry)
    return TestLogin(
        name=_text(fields, "name", required=True).strip(),
        origin=local_origin(_text(fields, "origin", required=True)),
        username=_text(fields, "username", required=True),
        password=_text(fields, "password", required=True),
        note=_text(fields, "note", required=False).strip(),
    )


def _label(index: int, entry: object) -> str:
    name = entry.get("name") if isinstance(entry, dict) else None
    named = cast("object", name)
    if isinstance(named, str) and named.strip():
        return f"Login {index + 1} ({named.strip()[:60]})"
    return f"Login {index + 1}"


def _entries(data: object) -> list[object]:
    """Return the file's login entries; TypeError or ValueError for a wrong shape."""
    if not isinstance(data, dict):
        raise TypeError('The file must be a JSON object: {"version": 1, "logins": []}')
    document = cast("dict[str, object]", data)
    if document.get("version") != 1:
        raise ValueError("version must be 1")
    logins = document.get("logins")
    if not isinstance(logins, list):
        raise TypeError("logins must be a list")
    return cast("list[object]", logins)


def parse_test_logins(root: str, raw: bytes) -> TestLoginFile:
    """Parse a test-logins file; invalid entries become errors, never values.

    Error messages name entries by position and name only: user names and
    passwords never appear in them.
    """
    if len(raw) > MAX_FILE_BYTES:
        return _file(
            root, (), [f"The file is larger than {MAX_FILE_BYTES // 1024} KiB"]
        )
    try:
        entries = _entries(json.loads(raw.decode("utf-8")))
    except UnicodeDecodeError:
        return _file(root, (), ["The file is not UTF-8 text"])
    except json.JSONDecodeError as exc:
        where = f"line {exc.lineno}, column {exc.colno}"
        return _file(root, (), [f"Not valid JSON ({exc.msg}, {where})"])
    except (TypeError, ValueError) as exc:
        return _file(root, (), [str(exc)])
    logins: list[TestLogin] = []
    errors: list[str] = []
    if len(entries) > MAX_LOGINS:
        errors.append(f"Only the first {MAX_LOGINS} logins are used")
    names: set[str] = set()
    for index, entry in enumerate(entries[:MAX_LOGINS]):
        try:
            login = _login(entry)
        except (TypeError, ValueError) as exc:
            errors.append(f"{_label(index, entry)}: {exc}")
            continue
        if login.name.casefold() in names:
            errors.append(f"{_label(index, entry)}: name is used twice")
            continue
        names.add(login.name.casefold())
        logins.append(login)
    return _file(root, logins, errors)


def _file(
    root: str, logins: Sequence[TestLogin], errors: Sequence[str]
) -> TestLoginFile:
    shown = list(errors[:MAX_ERRORS])
    if len(errors) > MAX_ERRORS:
        shown.append(f"… and {len(errors) - MAX_ERRORS} more errors")
    return TestLoginFile(
        root=root, logins=tuple(logins), errors=tuple(shown), present=True
    )


def format_hint(path: str) -> str:
    """Return the one sentence that tells the agent where test logins go."""
    return (
        f"If the app has a login, keep its test accounts in {path} as "
        '{"version":1,"logins":[{"name","origin":"http://localhost:<port>",'
        '"username","password"}]} so the user can fill them into the preview.'
    )
