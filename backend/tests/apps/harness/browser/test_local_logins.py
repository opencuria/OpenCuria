"""Test logins: the file format, local origins and what the agent is told."""

from __future__ import annotations

import json

import pytest

from apps.harness.browser.local_logins import (
    MAX_ERRORS,
    MAX_FILE_BYTES,
    MAX_LOGINS,
    TestLogin,
    TestLoginFile,
    format_hint,
    is_local_origin,
    local_origin,
    local_port,
    parse_test_logins,
    preview_origin,
    same_local_origin,
)

ROOT = "/workspace/app"


def _file(*logins: object, **extra: object) -> bytes:
    return json.dumps({"version": 1, "logins": list(logins), **extra}).encode()


def _login(**fields: object) -> dict[str, object]:
    return {
        "name": "Admin",
        "origin": "http://localhost:5173",
        "username": "admin@example.com",
        "password": "admin",
        **fields,
    }


def test_parses_a_valid_file_into_logins_of_local_origins() -> None:
    found = parse_test_logins(
        ROOT,
        _file(
            _login(note=" Role admin "),
            _login(name="Viewer", origin="https://127.0.0.1:8443/", username="v"),
        ),
    )

    assert found.valid
    assert found.path == "/workspace/app/.opencuria/test-logins.json"
    assert found.logins == (
        TestLogin(
            "Admin", "http://localhost:5173", "admin@example.com", "admin", "Role admin"
        ),
        TestLogin("Viewer", "https://127.0.0.1:8443", "v", "admin"),
    )


@pytest.mark.parametrize(
    ("raw", "error"),
    [
        (b"{", "Not valid JSON (Expecting property name enclosed in double quotes"),
        (b"\xff", "The file is not UTF-8 text"),
        (b"[]", "The file must be a JSON object"),
        (b'{"version": 2, "logins": []}', "version must be 1"),
        (b'{"version": 1, "logins": {}}', "logins must be a list"),
        (b" " * (MAX_FILE_BYTES + 1), "The file is larger than 64 KiB"),
    ],
)
def test_reports_a_file_it_cannot_read(raw: bytes, error: str) -> None:
    found = parse_test_logins(ROOT, raw)

    assert found.present
    assert not found.valid
    assert found.logins == ()
    assert found.errors[0].startswith(error)


@pytest.mark.parametrize(
    ("entry", "error"),
    [
        ("text", "Login 1: must be an object"),
        (_login(name=""), "Login 1: name is missing"),
        ({**_login(), "name": None}, "Login 1: name is missing"),
        (_login(username=7), "Login 1 (Admin): username must be text"),
        (_login(password="x" * 1025), "Login 1 (Admin): password is too long"),
        (
            _login(origin="https://example.com"),
            "Login 1 (Admin): origin must be a local origin like http://localhost:5173",
        ),
        (
            _login(origin="http://localhost"),
            "Login 1 (Admin): origin needs a port, e.g. http://localhost:5173",
        ),
        (
            _login(origin="http://localhost:5173/login"),
            "Login 1 (Admin): origin must be a local origin",
        ),
        (_login(origin="http://user@localhost:5173"), "Login 1 (Admin): origin must"),
        (_login(origin="ftp://localhost:21"), "Login 1 (Admin): origin must"),
        (_login(origin="http://localhost:99999"), "Login 1 (Admin): origin must"),
        (_login(note=3), "Login 1 (Admin): note must be text"),
    ],
)
def test_skips_and_reports_invalid_entries(entry: object, error: str) -> None:
    found = parse_test_logins(ROOT, _file(entry, _login(name="Viewer")))

    assert [login.name for login in found.logins] == ["Viewer"]
    assert len(found.errors) == 1
    assert found.errors[0].startswith(error)


def test_errors_never_contain_user_names_or_passwords() -> None:
    found = parse_test_logins(
        ROOT,
        _file(
            _login(origin="https://evil.test", username="who", password="pw-123"),
            _login(),
        ),
    )

    assert found.errors == (
        "Login 1 (Admin): origin must be a local origin like http://localhost:5173",
    )
    assert "pw-123" not in found.errors[0]
    assert "who" not in found.errors[0]


def test_names_are_unique_and_the_number_of_logins_and_errors_is_bounded() -> None:
    twice = parse_test_logins(ROOT, _file(_login(), _login(name="admin")))
    many = parse_test_logins(
        ROOT, _file(*(_login(name=f"u{i}") for i in range(MAX_LOGINS + 1)))
    )
    broken = parse_test_logins(ROOT, _file(*(["x"] * (MAX_ERRORS + 3))))

    assert twice.errors == ("Login 2 (admin): name is used twice",)
    assert len(many.logins) == MAX_LOGINS
    assert many.errors == (f"Only the first {MAX_LOGINS} logins are used",)
    assert len(broken.errors) == MAX_ERRORS + 1
    assert broken.errors[-1] == "… and 3 more errors"


def test_an_absent_file_is_not_valid_and_an_empty_one_is() -> None:
    assert not TestLoginFile(root=ROOT).valid
    assert parse_test_logins(ROOT, _file()).valid


@pytest.mark.parametrize(
    ("origin", "local", "port"),
    [
        ("http://localhost:5173", True, 5173),
        ("https://127.0.0.1:8443", True, 8443),
        ("http://localhost", True, 80),
        ("https://localhost", True, 443),
        ("https://example.com", False, None),
        ("http://[::1]:5173", False, None),
        ("null", False, None),
        ("http://localhost:5173/path", False, None),
    ],
)
def test_knows_local_origins_of_the_workspace(
    origin: str, local: bool, port: int | None
) -> None:
    assert is_local_origin(origin) is local
    assert local_port(origin) == port


def test_a_login_fits_its_scheme_and_port_on_either_loopback_name() -> None:
    login = TestLogin("Admin", "http://localhost:5173", "a", "b")

    assert same_local_origin(login, "http://localhost:5173")
    assert same_local_origin(login, "http://127.0.0.1:5173")
    assert not same_local_origin(login, "https://localhost:5173")
    assert not same_local_origin(login, "http://localhost:5174")
    assert not same_local_origin(login, "http://example.com:5173")
    assert not same_local_origin(
        TestLogin("Bad", "http://example.com:5173", "a", "b"), "http://localhost:5173"
    )
    assert TestLoginFile(ROOT, (login,), present=True).matching(
        "http://127.0.0.1:5173"
    ) == (login,)


def test_normalizes_local_origins_and_names_the_preview_origin() -> None:
    assert local_origin(" HTTP://LocalHost:5173/ ") == "http://localhost:5173"
    assert preview_origin(3000) == "http://localhost:3000"


def test_the_agents_hint_names_the_path_and_the_format() -> None:
    hint = format_hint("/workspace/app/.opencuria/test-logins.json")

    assert hint.startswith(
        "If the app has a login, keep its test accounts in "
        "/workspace/app/.opencuria/test-logins.json as "
    )
    assert '"origin":"http://localhost:<port>"' in hint
    assert len(hint.split()) < 40
