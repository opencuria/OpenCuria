"""Tests for the URL configuration: the API object, its handlers and routes."""

from __future__ import annotations

import json

import pytest
from django.db import InterfaceError, OperationalError
from django.test import Client, RequestFactory
from django.urls import resolve

from apps.accounts.api_auth import JWTAuth
from apps.credentials.api.oauth import callback as mcp_oauth_callback
from common.exceptions import InvalidRequestError, ServiceUnavailableError
from config.urls import invalid_request, service_unavailable


def test_health_check_answers_without_authentication(client: Client) -> None:
    """Load balancers reach the health check without credentials."""
    response = client.get("/api/v1/health/")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_check_does_not_disclose_the_version(client, settings):
    settings.OPENCURIA_VERSION = "1.0"

    response = client.get("/api/v1/health/")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize(
    ("installed", "version", "major"),
    [
        ("1.43", "1.43", 1),
        ("2.1-dev.7", "2.1-dev.7", 2),
        ("0.0-local", "0.0-local", 0),
        ("some-branch", "0.0-local", 0),
    ],
)
def test_everybody_may_ask_for_the_version(client, settings, installed, version, major):
    """Open tabs, apps and installers do, also while the database is away."""
    settings.OPENCURIA_VERSION = installed

    response = client.get(
        "/api/v1/version/", headers={"Authorization": "Bearer expired"}
    )

    assert response.status_code == 200
    assert response.json() == {"version": version, "major": major}


@pytest.mark.django_db
def test_routes_require_authentication_by_default(client: Client) -> None:
    """Every router inherits the API's authentication."""
    response = client.get("/api/v1/plugins/")

    assert response.status_code == 401


@pytest.mark.django_db
def test_an_invalid_token_is_refused(client: Client) -> None:
    """A bearer token that no scheme accepts is a 401."""
    response = client.get(
        "/api/v1/plugins/", headers={"Authorization": "Bearer not-a-token"}
    )

    assert response.status_code == 401


def test_service_unavailable_is_a_retryable_503() -> None:
    """An unreachable backend process answers 503 with the error's code."""
    request = RequestFactory().get("/api/v1/anything/")

    response = service_unavailable(
        request, ServiceUnavailableError("Execution offline", code="execution_down")
    )

    assert response.status_code == 503
    assert json.loads(response.content) == {
        "detail": "Execution offline",
        "code": "execution_down",
    }


@pytest.mark.parametrize(
    "problem",
    [
        OperationalError("server closed the connection unexpectedly"),
        InterfaceError("connection already closed"),
    ],
)
def test_a_database_that_is_away_is_no_answer(
    client: Client, monkeypatch: pytest.MonkeyPatch, problem: Exception
) -> None:
    """Clients repeat reads and messages after a 503 without a code."""

    def lose_connection(_auth: JWTAuth, _request: object, _token: str) -> object:
        raise problem

    monkeypatch.setattr(JWTAuth, "authenticate", lose_connection)

    response = client.get(
        "/api/v1/plugins/", headers={"Authorization": "Bearer any-token"}
    )

    assert response.status_code == 503
    assert response.json() == {"detail": "The database is not available. Try again."}


def test_invalid_request_is_a_client_error() -> None:
    """Missing or malformed request context answers 400 invalid_request."""
    request = RequestFactory().get("/api/v1/anything/")

    response = invalid_request(request, InvalidRequestError("Header missing"))

    assert response.status_code == 400
    assert json.loads(response.content) == {
        "detail": "Header missing",
        "code": "invalid_request",
    }


def test_the_oauth_callback_is_served_outside_the_api() -> None:
    """Providers redirect to a plain Django view that needs no API auth."""
    match = resolve("/api/v1/mcp-oauth/callback/")

    assert match.func is mcp_oauth_callback
    assert match.url_name == "mcp_oauth_callback"


def test_unknown_paths_are_not_found(client: Client) -> None:
    """Paths outside the API, the callback and the admin do not resolve."""
    response = client.get("/api/v2/health/")

    assert response.status_code == 404
