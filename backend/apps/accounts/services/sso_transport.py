"""HTTP transport to the configured SSO provider's token endpoint.

The only owner of an ``httpx.Client`` in accounts. The endpoint comes from the
deployment settings, not from users, and may be a private address (an
in-cluster Keycloak), so requests are not pinned to public egress.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

import httpx

#: Wall-clock limit of one token request.
TOKEN_REQUEST_TIMEOUT = httpx.Timeout(10.0)


class SsoProviderUnreachableError(Exception):
    """The provider did not answer (connection failure or timeout)."""


@dataclass(frozen=True)
class SsoResponse:
    """Status and body of one provider answer."""

    status_code: int
    body: bytes


def post_form(
    url: str,
    form: Mapping[str, str],
    *,
    transport: httpx.BaseTransport | None = None,
) -> SsoResponse:
    """POST a URL-encoded form and return the provider's answer.

    Raises:
        SsoProviderUnreachableError: No answer arrived in time.
    """
    try:
        with httpx.Client(
            timeout=TOKEN_REQUEST_TIMEOUT,
            transport=transport,
            follow_redirects=False,
        ) as client:
            response = client.post(url, data=dict(form))
    except httpx.TransportError as exc:
        raise SsoProviderUnreachableError(str(exc)) from exc
    return SsoResponse(status_code=response.status_code, body=response.content)
