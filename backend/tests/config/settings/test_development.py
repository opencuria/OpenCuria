"""Development settings: the database of ``scripts/setup-dev.sh``, static files."""

from __future__ import annotations

import json

import pytest
from django.test import Client
from pytest_django.fixtures import Settings

from tests.config.interpreter_fixtures import run_python


@pytest.mark.parametrize(
    ("environ", "password"),
    [({}, "opencuria"), ({"DB_PASSWORD": "my-own"}, "my-own")],
)
def test_the_database_is_the_local_one_unless_the_environment_names_another(
    environ: dict[str, str], password: str
) -> None:
    result = run_python(
        "import json; from django.conf import settings; "
        "print(json.dumps(settings.DATABASES['default']))",
        DJANGO_SETTINGS_MODULE="config.settings.development",
        **environ,
    )

    assert result.returncode == 0, result.stderr
    database = json.loads(result.stdout)
    assert (database["ENGINE"], database["HOST"], database["PORT"]) == (
        "common.postgresql",
        "localhost",
        "5432",
    )
    assert (database["NAME"], database["USER"]) == ("opencuria", "opencuria")
    assert database["PASSWORD"] == password


def test_static_files_are_served_from_the_apps_without_collectstatic(
    client: Client, settings: Settings
) -> None:
    assert not settings.DEBUG

    response = client.get("/static/admin/css/base.css")

    assert response.status_code == 200
    assert response.headers["Content-Type"].startswith("text/css")
    assert b"".join(response)
