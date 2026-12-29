"""OAuth protocol errors (RFC 6749 section 5.2, RFC 7591 section 3.2.2)."""

from __future__ import annotations


class OAuthError(Exception):
    """A request the authorization server refuses, with its OAuth error code.

    ``code`` is the RFC error code the response sends as ``error``;
    ``description`` is shown to the client (never secrets); ``status`` is the
    HTTP status of the JSON error response.
    """

    def __init__(self, code: str, description: str, *, status: int = 400) -> None:
        self.code = code
        self.description = description
        self.status = status
        super().__init__(f"{code}: {description}")


class ClientError(Exception):
    """The client is unknown or its metadata is unusable.

    Authorization requests from such clients are never redirected back to
    them; the user sees the message instead.
    """

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(message)
