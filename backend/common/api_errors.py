"""HTTP error payloads shared by adapters."""

from ninja import Status


def api_key_permission_denied(permission: str) -> Status[dict[str, str]]:
    """Return the HTTP error for a missing API key permission."""
    return Status(
        403,
        {
            "detail": f"API key lacks permission: {permission}",
            "code": "permission_denied",
        },
    )
