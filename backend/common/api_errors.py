"""HTTP error payloads shared by adapters."""

from ninja import Status

from common.exceptions import ServiceError
from common.schemas import ErrorOut


def api_key_permission_denied(permission: str) -> Status[dict[str, str]]:
    """Return the HTTP error for a missing API key permission."""
    return Status(
        403,
        {
            "detail": f"API key lacks permission: {permission}",
            "code": "permission_denied",
        },
    )


def error_status(status: int, exc: ServiceError) -> Status[ErrorOut]:
    """Return a service error as ``ErrorOut`` with the given HTTP status."""
    return Status(
        status,
        ErrorOut(detail=exc.message, code=exc.code, gaps=getattr(exc, "gaps", None)),
    )
