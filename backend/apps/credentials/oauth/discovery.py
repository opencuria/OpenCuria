"""OAuth metadata discovery and dynamic client registration for MCP servers."""

from __future__ import annotations

import re
from urllib.parse import ParseResult, urlparse

from pydantic import JsonValue

from apps.credentials.exceptions import OAuthError
from apps.credentials.models import McpOAuthClientRegistration
from common.utils import encrypt_value

from . import transport
from .metadata import validate_oauth_server_url
from .repositories import McpOAuthRepository, RegistrationValues

#: A JSON object an OAuth or MCP metadata endpoint returned.
JsonObject = dict[str, JsonValue]


def _get_json(url: str) -> JsonObject:
    status, _, payload = transport.request("GET", url)
    if status >= 400 or not isinstance(payload, dict):
        raise OAuthError("OAuth metadata request failed")
    return payload


def _post_registration(url: str, body: JsonObject) -> JsonObject:
    status, _, payload = transport.request(
        "POST", url, json_body=body, headers={"Content-Type": "application/json"}
    )
    if status >= 400 or not isinstance(payload, dict):
        raise OAuthError("OAuth client registration failed")
    return payload


def _issuer_metadata(issuer: str) -> JsonObject:
    transport.validate_endpoint(issuer)
    parsed = urlparse(issuer)
    path = parsed.path.rstrip("/")
    origin = f"https://{parsed.netloc}"
    candidates: list[str] = []
    if path:
        # RFC 8414 well-known insertion: place the well-known component
        # before the issuer path (not after it). Keep the historical suffix
        # variants as compatibility fallbacks, still requiring issuer match.
        candidates.extend(
            [
                f"{origin}/.well-known/oauth-authorization-server{path}",
                f"{origin}/.well-known/openid-configuration{path}",
                f"{origin}{path}/.well-known/oauth-authorization-server",
                f"{issuer.rstrip('/')}/.well-known/openid-configuration",
                f"{origin}{path}/.well-known/openid-configuration",
            ]
        )
    candidates.extend(
        [
            f"{origin}/.well-known/oauth-authorization-server",
            f"{origin}/.well-known/openid-configuration",
        ]
    )
    for candidate in dict.fromkeys(candidates):
        try:
            payload = _get_json(candidate)
        except OAuthError:
            continue
        if payload.get("issuer") == issuer:
            return payload
    raise OAuthError("OAuth authorization server metadata is unavailable")


def _is_plain_https(parsed: ParseResult) -> bool:
    """Whether *parsed* is HTTPS with a host and no userinfo, query or fragment."""
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    return not (parsed.username or parsed.password or parsed.query or parsed.fragment)


def _resource_matches(server_url: str, resource: str) -> bool:
    try:
        server, candidate = urlparse(server_url), urlparse(resource)
        if not _is_plain_https(candidate):
            return False
        server_port, resource_port = server.port or 443, candidate.port or 443
    except ValueError:
        return False
    if (
        server.scheme != "https"
        or (server.hostname or "").lower() != (candidate.hostname or "").lower()
        or server_port != resource_port
    ):
        return False
    server_path = (server.path or "/").rstrip("/") or "/"
    resource_path = (candidate.path or "/").rstrip("/") or "/"
    return server_path == resource_path or server_path.startswith(
        resource_path.rstrip("/") + "/"
    )


def validated_scope(value: str) -> str:
    """Return a bounded OAuth scope string (RFC 6749 scope-token chars)."""
    if len(value) > 2048:
        raise OAuthError("OAuth scope is invalid")
    parts = value.split()
    if any(not re.fullmatch(r"[\x21\x23-\x5B\x5D-\x7E]+", part) for part in parts):
        raise OAuthError("OAuth scope is invalid")
    return " ".join(parts)


def _challenge_scope_from_header(challenge: str) -> str:
    bearer = re.search(r"(?i)Bearer\s+", challenge)
    if not bearer:
        return ""
    rest = challenge[bearer.end() :]
    next_scheme = re.search(r"(?i),\s*(?:Basic|Digest|Bearer)\s+", rest)
    params = rest[: next_scheme.start()] if next_scheme else rest
    match = re.search(r'(?i)\bscope\s*=\s*(?:"([^"]*)"|([^,\s]+))', params)
    value = (match.group(1) or match.group(2) or "").strip() if match else ""
    try:
        return validated_scope(value)
    except OAuthError:
        return ""


def _validate_resource_metadata_endpoint(server_url: str, endpoint: str) -> None:
    transport.validate_endpoint(server_url, oauth_server_url=True)
    server, candidate = urlparse(server_url), urlparse(endpoint)
    try:
        server_port, candidate_port = server.port or 443, candidate.port or 443
    except ValueError:
        raise OAuthError("Protected resource metadata URL is invalid") from None
    if (
        not _is_plain_https(candidate)
        or candidate.hostname != server.hostname
        or candidate_port != server_port
    ):
        raise OAuthError("Protected resource metadata URL escaped its MCP origin")


def _normalized_server_url(server_url: str) -> str:
    """Return *server_url* if it is a normalized, publicly resolvable MCP URL."""
    if not server_url:
        raise OAuthError("OAuth MCP server URL is invalid")
    try:
        normalized_server_url = validate_oauth_server_url(server_url)
    except ValueError:
        raise OAuthError("OAuth MCP server URL must be a valid HTTPS URL") from None
    if normalized_server_url != server_url:
        raise OAuthError("OAuth MCP server URL must be normalized")
    transport.validate_endpoint(server_url, oauth_server_url=True)
    return server_url


def _challenge(server_url: str) -> tuple[str, str]:
    """Probe the MCP endpoint; return the scope and metadata URL of a 401."""
    try:
        status, headers, _ = transport.request("GET", server_url)
    except OAuthError:
        return "", ""
    if status != 401:
        return "", ""
    challenge = headers.get("www-authenticate", "")
    match = re.search(
        r'(?i)resource_metadata\s*=\s*(?:"([^"\s]+)"|([^,\s]+))', challenge
    )
    metadata_url = (match.group(1) or match.group(2)) if match else ""
    return _challenge_scope_from_header(challenge), metadata_url


def _protected_resource(server_url: str, metadata_url: str) -> tuple[JsonObject, str]:
    """Fetch the first protected-resource document naming *server_url*.

    Returns the document and the resource identifier it names.
    """
    parsed = urlparse(server_url)
    origin = f"https://{parsed.netloc}"
    path = parsed.path.rstrip("/")
    candidates = [metadata_url] if metadata_url else []
    if path:
        # RFC 9728 defines path-inserted protected-resource well-known URLs.
        candidates.extend(
            [
                f"{origin}/.well-known/oauth-protected-resource{path}",
                f"{origin}{path}/.well-known/oauth-protected-resource",
            ]
        )
    candidates.append(f"{origin}/.well-known/oauth-protected-resource")
    for endpoint in dict.fromkeys(candidates):
        if metadata_url and endpoint == metadata_url:
            _validate_resource_metadata_endpoint(server_url, endpoint)
        try:
            document = _get_json(endpoint)
        except OAuthError:
            continue
        resource = document.get("resource")
        if isinstance(resource, str) and _resource_matches(server_url, resource):
            return document, resource
    raise OAuthError("MCP protected resource metadata is unavailable or mismatched")


def _authorization_issuer(protected: JsonObject) -> str:
    """Return the first authorization server a protected resource names."""
    auth_servers = protected.get("authorization_servers")
    if not isinstance(auth_servers, list) or not auth_servers:
        raise OAuthError("MCP metadata does not identify an authorization server")
    issuer = auth_servers[0]
    if not isinstance(issuer, str):
        raise OAuthError("MCP metadata does not identify an authorization server")
    # An Authorization Server Identifier is an HTTPS issuer URL and the
    # PRM issuer must be accepted as-is; no discovery fallback is allowed.
    transport.validate_endpoint(issuer)
    return issuer


def _validated_issuer_metadata(issuer: str) -> JsonObject:
    """Fetch the issuer's metadata and require its endpoints and PKCE S256."""
    metadata = _issuer_metadata(issuer)
    for key in ("authorization_endpoint", "token_endpoint"):
        endpoint = metadata.get(key)
        if not isinstance(endpoint, str):
            raise OAuthError("OAuth server metadata is missing required endpoints")
        transport.validate_endpoint(endpoint)
    if metadata.get("issuer") != issuer:
        raise OAuthError("OAuth issuer does not match protected resource metadata")
    methods = metadata.get("code_challenge_methods_supported")
    if not isinstance(methods, list) or "S256" not in methods:
        raise OAuthError("OAuth server must support PKCE S256")
    return metadata


def discover(server_url: str) -> tuple[JsonObject, JsonObject, str]:
    """Discover protected-resource and authorization-server metadata.

    Returns the protected-resource document (with the 401 challenge's scope
    as ``_challenge_scope``), the authorization server metadata and the
    resource identifier.
    """
    server_url = _normalized_server_url(server_url)
    scope, metadata_url = _challenge(server_url)
    protected, resource = _protected_resource(server_url, metadata_url)
    metadata = _validated_issuer_metadata(_authorization_issuer(protected))
    return {**protected, "_challenge_scope": scope}, metadata, resource


def metadata_text(metadata: JsonObject, key: str) -> str:
    """Return a string field of validated server metadata, else raise."""
    value = metadata.get(key)
    if not isinstance(value, str):
        raise OAuthError("OAuth server metadata is missing required endpoints")
    return value


_AUTH_METHODS = ("none", "client_secret_basic", "client_secret_post")


def _auth_method(metadata: JsonObject) -> str:
    """Pick the first client authentication method the server supports."""
    supported = metadata.get("token_endpoint_auth_methods_supported") or list(
        _AUTH_METHODS
    )
    if not isinstance(supported, list):
        raise OAuthError("OAuth token authentication metadata is invalid")
    method = next((value for value in _AUTH_METHODS if value in supported), None)
    if method is None:
        raise OAuthError("OAuth server has no supported client authentication method")
    return method


def _registered_client(result: JsonObject, method: str) -> tuple[str, str]:
    """Return the client id and secret a registration response grants."""
    client_id = result.get("client_id")
    returned_method = result.get("token_endpoint_auth_method", method)
    secret = result.get("client_secret", "")
    if not isinstance(client_id, str) or not client_id or returned_method != method:
        raise OAuthError("OAuth client registration response is invalid")
    if (method == "none" and secret) or (
        method != "none" and (not isinstance(secret, str) or not secret)
    ):
        raise OAuthError("OAuth client registration credentials are invalid")
    return client_id, secret if isinstance(secret, str) else ""


def register_client(
    server_url: str, callback: str, metadata: JsonObject
) -> McpOAuthClientRegistration:
    """Reuse or dynamically register the OpenCuria client for one issuer."""
    issuer = metadata_text(metadata, "issuer")
    existing = McpOAuthRepository.registration(server_url, callback, issuer)
    if existing:
        return existing
    endpoint = metadata.get("registration_endpoint")
    if not isinstance(endpoint, str):
        raise OAuthError("OAuth server does not support dynamic client registration")
    method = _auth_method(metadata)
    transport.validate_endpoint(endpoint)
    client_id, secret = _registered_client(
        _post_registration(
            endpoint,
            {
                "client_name": "OpenCuria",
                "redirect_uris": [callback],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": method,
            },
        ),
        method,
    )
    return McpOAuthRepository.save_registration(
        RegistrationValues(
            server_url=server_url,
            callback_url=callback,
            issuer=issuer,
            client_id=client_id,
            encrypted_client_secret=encrypt_value(secret) if secret else "",
            authorization_endpoint=metadata_text(metadata, "authorization_endpoint"),
            token_endpoint=metadata_text(metadata, "token_endpoint"),
            registration_endpoint=endpoint,
            token_endpoint_auth_method=method,
            scopes_supported=metadata.get("scopes_supported", []),
        )
    )
