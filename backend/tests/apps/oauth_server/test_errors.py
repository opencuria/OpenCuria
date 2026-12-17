"""OAuth errors carry their RFC code, a client-safe description and status."""

from __future__ import annotations

from apps.oauth_server.errors import ClientError, OAuthError


def test_errors_keep_what_the_response_needs() -> None:
    error = OAuthError("invalid_client", "Unknown client", status=401)
    assert (error.error, error.description, error.status) == (
        "invalid_client",
        "Unknown client",
        401,
    )
    assert str(error) == "invalid_client: Unknown client"
    assert OAuthError("invalid_grant", "x").status == 400
    assert ClientError("Unknown app").message == "Unknown app"
