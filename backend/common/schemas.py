"""
Response schemas shared by the REST adapters of all apps.

Kept app-neutral so feature apps never import another app's schemas just
to describe an error response.
"""

from __future__ import annotations

from typing import Literal

from ninja import Schema


class CredentialGapOut(Schema):
    """A plugin credential a workspace still lacks (metadata, never secrets)."""

    plugin_id: str
    plugin_name: str
    key: str
    service_id: str
    service_name: str
    credential_type: str


class ErrorOut(Schema):
    """Standard error response with optional safe dependency-gap details."""

    detail: str
    code: str = "error"
    #: The missing plugin credentials of a ``missing_plugin_credentials`` error.
    gaps: list[CredentialGapOut] | None = None


class HealthOut(Schema):
    """Liveness answer of the unauthenticated health check."""

    status: Literal["ok"]


class VersionOut(Schema):
    """The version of the backend, for open tabs, apps and installers."""

    version: str
    #: Apps of another major version than this may not work.
    major: int
