"""Use production SQLite locking semantics in concurrent backend tests."""

import gc
import os
import socket
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest
from asgiref.sync import SyncToAsync
from django.conf import settings
from django.db import connection, connections
from django.test.utils import override_settings

from common.process_ownership import ExecutionProcessGuard
from tests.support.redis_guard import GUARD as REAL_REDIS_GUARD

#: Socket.IO events stay in the test process: no test opens a Redis connection.
IN_PROCESS_SOCKETIO = override_settings(SOCKETIO_REDIS_URL=None)


def pytest_configure() -> None:
    """Apply process-wide test settings before test modules are imported."""
    IN_PROCESS_SOCKETIO.enable()
    sys.addaudithook(REAL_REDIS_GUARD)


def pytest_unconfigure() -> None:
    """Restore the settings ``pytest_configure`` changed."""
    IN_PROCESS_SOCKETIO.disable()


@pytest.fixture(scope="session")
def django_db_modify_db_settings(
    django_db_modify_db_settings_parallel_suffix: None,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """Avoid shared-cache in-memory locks that bypass SQLite's busy timeout."""
    # Test identities never leave the disposable test database. Authentication
    # contracts do not depend on expensive production password stretching.
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    if connection.vendor == "sqlite":
        directory = tmp_path_factory.mktemp("backend-sqlite")
        connection.settings_dict["TEST"]["NAME"] = str(directory / "db.sqlite3")


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup: None) -> Iterator[None]:
    """Close what async tests left open before the test databases are dropped.

    Outside ``async_to_sync``, ``sync_to_async`` runs in one process-wide
    thread whose connection stays open, and async tests leave database
    wrappers as unreachable cycles until the garbage collector frees them.
    Either session keeps PostgreSQL from dropping the test database.
    """
    yield
    gc.collect()
    SyncToAsync.single_thread_executor.submit(connections.close_all).result()


@pytest.fixture(scope="session", autouse=True)
def fast_test_password_hashing() -> Iterator[None]:
    """Avoid production PBKDF work for thousands of disposable fixture users.

    This override is scoped to pytest only. Keep PBKDF2 as a fallback for any
    pre-hashed fixture; production and live application settings are untouched.
    """
    with override_settings(
        PASSWORD_HASHERS=[
            "django.contrib.auth.hashers.MD5PasswordHasher",
            "django.contrib.auth.hashers.PBKDF2PasswordHasher",
        ]
    ):
        yield


@pytest.fixture(autouse=True)
def no_real_redis() -> Iterator[None]:
    """Fail a test that tried to connect to the Redis of ``REDIS_URL``."""
    yield
    attempts = REAL_REDIS_GUARD.take()
    if attempts:
        pytest.fail(f"connected to the real Redis: {attempts}")


@pytest.fixture(autouse=True)
def clear_cache() -> None:
    """Start every test with empty throttles, login counters and nonces."""
    from django.core.cache import cache

    cache.clear()


#: One ``socket.getaddrinfo`` answer: family, type, protocol, name, address.
AddressInfo = tuple[
    socket.AddressFamily, socket.SocketKind, int, str, tuple[object, ...]
]

#: Public address returned for names a test does not list.
FAKE_DNS_PUBLIC_ADDRESS = "93.184.216.34"


@pytest.fixture
def fake_dns(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """Resolve hosts offline for egress checks; tests edit the returned table.

    IP literals resolve as the system resolver would (``AI_NUMERICHOST``),
    listed names return their answers (``[]`` = NXDOMAIN) and every other
    name returns one public address.
    """
    real_getaddrinfo = socket.getaddrinfo
    table: dict[str, list[str]] = {"localhost": ["127.0.0.1", "::1"]}

    def getaddrinfo(
        host: str | bytes | None,
        port: str | int | None,
        *_args: object,
        **_kwargs: object,
    ) -> Sequence[AddressInfo]:
        try:
            return real_getaddrinfo(
                host, port, type=socket.SOCK_STREAM, flags=socket.AI_NUMERICHOST
            )
        except socket.gaierror:
            pass
        answers = table.get(str(host).lower(), [FAKE_DNS_PUBLIC_ADDRESS])
        if not answers:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return [
            (
                socket.AF_INET6 if ":" in answer else socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                (answer, port),
            )
            for answer in answers
        ]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    return table


class ProcessScopedGuard(ExecutionProcessGuard):
    """An execution guard whose process end a test can simulate.

    A started guard keeps its lock until process exit; tests share one process,
    so :meth:`end_process` closes the descriptor in its place.
    """

    def end_process(self) -> None:
        """Release the lock as the end of the owning process would."""
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None


class ExecutionGuards:
    """Execution process guards of one test, released when the test ends."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.guards: list[ProcessScopedGuard] = []

    def __call__(self, name: str = "execution.lock") -> ProcessScopedGuard:
        """Return a new guard on the lock file *name* of this test."""
        self.guards.append(ProcessScopedGuard(self.directory / name))
        return self.guards[-1]

    @staticmethod
    def exit(guard: ProcessScopedGuard) -> None:
        """Release *guard*'s lock as the end of its process would."""
        guard.end_process()


@pytest.fixture
def execution_guards(tmp_path: Path) -> Iterator[ExecutionGuards]:
    """Make execution process guards whose locks die with the test."""
    guards = ExecutionGuards(tmp_path)
    yield guards
    for guard in guards.guards:
        guards.exit(guard)
