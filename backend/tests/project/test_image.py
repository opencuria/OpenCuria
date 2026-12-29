"""The backend image and the health check compose.release.yml runs in it.

Docker is no part of the test environment, so these tests run what the build
files say: the settings of the build command and the health check's script.
"""

from __future__ import annotations

import re
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import claude_agent_sdk
import pytest

from tests.apps.runners.support.workflows import run_program

BACKEND = Path(__file__).resolve().parents[2]
DOCKERFILE = (BACKEND / "Dockerfile").read_text(encoding="utf-8")
#: The stage that compiles the PostgreSQL driver, and the one that ships.
DRIVER, _, IMAGE = DOCKERFILE.rpartition("\nFROM ")


class HealthHandler(BaseHTTPRequestHandler):
    """Answers the health endpoint like the API and everything else with 404."""

    def do_GET(self) -> None:
        """Accept the host name the backend always allows."""
        healthy = (self.path, self.headers["Host"]) == (
            "/api/v1/health/",
            "localhost",
        )
        self.send_response(200 if healthy else 404)
        self.end_headers()

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        """Keep the test output clean."""


@pytest.fixture
def health_server() -> Iterator[int]:
    """Serve the health endpoint on a free port."""
    with HTTPServer(("127.0.0.1", 0), HealthHandler) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        yield server.server_port
        server.shutdown()
        thread.join()


def health_check(port: int) -> str:
    """Return the backend's health check script, pointed at *port*."""
    compose = (BACKEND.parent / "compose.release.yml").read_text(encoding="utf-8")
    script = re.search(r"- bash.*\n\s+- -c\n\s+- >-\n((?: {10}\S.*\n)+)", compose)
    assert script is not None, "compose.release.yml has no bash health check"
    # Folded YAML text; $$ is Compose's escape for a dollar sign.
    text = " ".join(script[1].split()).replace("$$", "$")
    assert "/dev/tcp/127.0.0.1/8000 " in text
    return text.replace("/8000 ", f"/{port} ")


def test_the_image_carries_the_running_code_only() -> None:
    copied = [
        source
        for arguments in re.findall(r"^COPY (.+)$", IMAGE, re.MULTILINE)
        for source in arguments.split()[:-1]
    ]

    assert sorted(copied) == [
        "apps",
        "common",
        "config",
        "constraints.txt",
        "entrypoint.sh",
        "manage.py",
        "requirements.txt",
    ]


def test_the_postgresql_driver_uses_the_libraries_the_image_updates() -> None:
    """Its wheels bundle old copies, which no update of the image reaches."""
    assert "pip wheel --no-cache-dir --no-deps --no-binary psycopg2-binary " in DRIVER
    assert "pip install --no-cache-dir /wheels/*.whl -r requirements.txt " in IMAGE
    assert "&& apt-get install -y --no-install-recommends libpq5 " in IMAGE
    # The compiler stays behind in the driver's stage.
    assert "gcc" not in IMAGE


def test_the_build_removes_the_cli_the_claude_sdk_bundles() -> None:
    """300 MB nothing starts here; an SDK that moves them fails this test."""
    bundled = Path(claude_agent_sdk.__file__).with_name("_bundled")

    assert (bundled / "claude").is_file()
    removed = "/usr/local/lib/python3.12/site-packages/claude_agent_sdk/_bundled"
    assert f"rm -r {removed} " in DOCKERFILE


def test_the_build_collects_the_static_files_with_its_placeholder_settings() -> None:
    command = re.search(
        r"&& ((?:[A-Z_]+=\S+ \\\n\s+)+)python manage\.py collectstatic --noinput$",
        DOCKERFILE,
        re.MULTILINE,
    )
    assert command is not None, "the Dockerfile collects no static files"
    placeholders = dict(
        setting.split("=", 1) for setting in command[1].replace("\\\n", " ").split()
    )

    program = [sys.executable, str(BACKEND / "manage.py"), "collectstatic"]
    result = run_program(
        [*program, "--noinput", "--dry-run"],
        env={"DJANGO_SETTINGS_MODULE": "config.settings.production", **placeholders},
    )

    assert result.returncode == 0, result.stderr
    assert "static file" in result.stdout
    assert "collectstatic" not in (BACKEND / "entrypoint.sh").read_text()


def test_the_health_check_accepts_a_healthy_api(health_server: int) -> None:
    assert run_program(["bash", "-c", health_check(health_server)]).returncode == 0


def test_the_health_check_fails_without_a_200(health_server: int) -> None:
    wrong_path = health_check(health_server).replace("/api/v1/health/", "/missing/")

    assert run_program(["bash", "-c", wrong_path]).returncode != 0


def test_the_health_check_fails_while_nothing_listens(health_server: int) -> None:
    refused = health_check(health_server).replace(f"/{health_server} ", "/1 ")

    assert run_program(["bash", "-c", refused]).returncode != 0


def test_no_service_needs_a_stop_signal_of_its_own() -> None:
    """The lifecycle worker heeds SIGTERM even as PID 1, like every other program."""
    compose = (BACKEND.parent / "compose.release.yml").read_text(encoding="utf-8")

    assert "entrypoint: [python, manage.py, recover_lifecycle]" in compose
    assert "stop_signal" not in compose
