"""HTTP request context shared by REST adapters."""

from __future__ import annotations

import uuid

from django.http import HttpRequest

from .exceptions import InvalidRequestError


def get_organization_id(request: HttpRequest) -> uuid.UUID:
    """Extract the organization ID from the X-Organization-Id header.

    Raises:
        InvalidRequestError: The header is missing or not a UUID (HTTP 400).
    """
    org_id_str = request.headers.get("X-Organization-Id")
    if not org_id_str:
        raise InvalidRequestError("X-Organization-Id header is required")
    try:
        return uuid.UUID(org_id_str)
    except ValueError:
        raise InvalidRequestError("Invalid X-Organization-Id header") from None
