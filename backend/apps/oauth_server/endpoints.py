"""Where the authorization server and its one protected resource live.

The issuer is ``PUBLIC_URL``. Tokens are issued for the MCP endpoint only
(their audience), so they never authenticate the REST API.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings

#: The public MCP endpoint, the only resource tokens are valid for.
MCP_PATH = "/api/v1/mcp"
AUTHORIZE_PATH = "/api/v1/oauth/authorize"
#: The token endpoint, where codes and refresh tokens are exchanged.
EXCHANGE_PATH = "/api/v1/oauth/token"
REGISTER_PATH = "/api/v1/oauth/register"
REVOKE_PATH = "/api/v1/oauth/revoke"
#: The web app's consent page.
CONSENT_PATH = "/oauth/authorize"
PROTECTED_RESOURCE_PATH = "/.well-known/oauth-protected-resource"
AUTHORIZATION_SERVER_PATH = "/.well-known/oauth-authorization-server"

#: Full access to the MCP endpoint in all of the user's organizations.
MCP_SCOPE = "mcp"
#: Asks for a refresh token; every grant gets one anyway.
OFFLINE_ACCESS = "offline_access"
SCOPES = (MCP_SCOPE, OFFLINE_ACCESS)

#: Lifetimes, in seconds.
ACCESS_TOKEN_SECONDS = 60 * 60
REFRESH_TOKEN_SECONDS = 30 * 24 * 60 * 60
CODE_SECONDS = 5 * 60
REQUEST_SECONDS = 10 * 60


def issuer() -> str:
    """Return the issuer: the public origin of this installation."""
    return str(settings.PUBLIC_URL).rstrip("/")


def public_url(path: str) -> str:
    """Return the public URL of *path* on this installation."""
    return f"{issuer()}{path}"


def mcp_resource() -> str:
    """Return the MCP endpoint's URL, the audience of every token."""
    return public_url(MCP_PATH)


def resource_metadata_url() -> str:
    """Return the URL of the MCP endpoint's protected resource metadata."""
    return public_url(f"{PROTECTED_RESOURCE_PATH}{MCP_PATH}")


def is_mcp_resource(value: str) -> bool:
    """Whether *value* names the MCP endpoint (a trailing slash is tolerated)."""
    return value.rstrip("/") == mcp_resource()


def protected_resource_metadata() -> dict[str, Any]:
    """Return the MCP endpoint's protected resource metadata (RFC 9728)."""
    return {
        "resource": mcp_resource(),
        "authorization_servers": [issuer()],
        "scopes_supported": [MCP_SCOPE],
        "bearer_methods_supported": ["header"],
        "resource_name": "OpenCuria",
    }


def authorization_server_metadata() -> dict[str, Any]:
    """Return the authorization server metadata (RFC 8414)."""
    return {
        "issuer": issuer(),
        "authorization_endpoint": public_url(AUTHORIZE_PATH),
        "token_endpoint": public_url(EXCHANGE_PATH),
        "registration_endpoint": public_url(REGISTER_PATH),
        "revocation_endpoint": public_url(REVOKE_PATH),
        "scopes_supported": list(SCOPES),
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "revocation_endpoint_auth_methods_supported": ["none"],
        "client_id_metadata_document_supported": True,
        "authorization_response_iss_parameter_supported": True,
    }
