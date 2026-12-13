"""Signed, path-bound links to workspace files.

Browsers load ``<img>``/``<video>`` sources and downloads without an
``Authorization`` header, so file URLs carry a signed token instead of an
access token. A token names one user, organization, workspace and path, the
operation it allows and its expiry. Read tokens expire on hour boundaries and
carry no nonce, so the same file keeps the same URL for a while and HTTP caches
work; access is re-checked on every request, so revoking membership or deleting
the workspace takes effect immediately. Blob tokens name one immutable Git
object instead of the file on disk, so a link streams the version it was
signed for.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, replace
from typing import Literal

from django.core import signing
from pydantic import JsonValue

#: Read links stay valid for one to two hours (expiry rounds to the hour).
READ_LINK_MIN_LIFETIME_SECONDS = 3600
#: An upload must start within this many seconds after its link was issued.
UPLOAD_LINK_LIFETIME_SECONDS = 15 * 60

_SALT = "opencuria.workspace-file-link"

FileOperation = Literal["read", "upload", "blob"]
UploadConflict = Literal["rename", "replace"]

_CODES: dict[str, str] = {"read": "r", "upload": "u", "blob": "b"}
_OBJECT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def is_object_id(value: object) -> bool:
    """Whether *value* is a full SHA-1 or SHA-256 Git object id."""
    return isinstance(value, str) and _OBJECT_ID.fullmatch(value) is not None


@dataclass(frozen=True)
class LinkScope:
    """Who a link is for and which workspace it opens."""

    user_id: int
    organization_id: str
    workspace_id: str


@dataclass(frozen=True)
class UploadTarget:
    """Where one upload writes and how many bytes it carries."""

    directory: str
    filename: str
    size: int
    conflict: UploadConflict


@dataclass(frozen=True)
class FileLinkClaims:
    """What a verified file link allows."""

    operation: FileOperation
    user_id: int
    organization_id: str
    workspace_id: str
    #: Read: the file or directory. Upload: the target directory. Blob: the
    #: file the blob is a version of (its name and type).
    path: str
    expires_at: int
    #: Upload only: requested file name, exact byte count and name conflicts.
    filename: str = ""
    size: int = 0
    conflict: UploadConflict = "rename"
    #: Blob only: the repository and the Git object streamed for ``path``.
    repo: str = ""
    object_id: str = ""


def read_link_expiry(now: float | None = None) -> int:
    """Return the shared expiry of read links issued at *now*."""
    current = int(time.time() if now is None else now)
    return (current // 3600 + 1) * 3600 + READ_LINK_MIN_LIFETIME_SECONDS


def _sign(payload: dict[str, str | int]) -> str:
    return signing.Signer(salt=_SALT).sign_object(payload, compress=True)


def _scoped(operation: str, scope: LinkScope) -> dict[str, str | int]:
    return {
        "o": operation,
        "u": int(scope.user_id),
        "g": str(scope.organization_id),
        "w": str(scope.workspace_id),
    }


def issue_read_token(scope: LinkScope, *, path: str, expires_at: int) -> str:
    """Return a deterministic token that lets the scope's user read *path*."""
    return _sign({**_scoped("r", scope), "p": path, "e": int(expires_at)})


def issue_blob_token(
    scope: LinkScope, *, path: str, repo: str, object_id: str, expires_at: int
) -> str:
    """Return a deterministic token that lets the scope's user read one Git blob."""
    return _sign(
        {
            **_scoped("b", scope),
            "p": path,
            "r": repo,
            "b": object_id,
            "e": int(expires_at),
        }
    )


def issue_upload_token(
    scope: LinkScope, target: UploadTarget, *, now: float | None = None
) -> tuple[str, int]:
    """Return a single-file upload token and its expiry."""
    expires_at = int(time.time() if now is None else now) + (
        UPLOAD_LINK_LIFETIME_SECONDS
    )
    payload: dict[str, str | int] = {
        **_scoped("u", scope),
        "p": target.directory,
        "f": target.filename,
        "s": int(target.size),
        "c": target.conflict,
        "e": expires_at,
    }
    return _sign(payload), expires_at


#: The decoded JSON object of a signed link.
SignedPayload = dict[str, JsonValue]


def _text(payload: SignedPayload, key: str) -> str | None:
    """Return a non-empty string field of a token payload, else None."""
    value = payload.get(key)
    return value if isinstance(value, str) and value else None


def _blob_claims(base: FileLinkClaims, payload: SignedPayload) -> FileLinkClaims | None:
    repo, object_id = _text(payload, "r"), payload.get("b")
    if repo is None or not isinstance(object_id, str) or not is_object_id(object_id):
        return None
    return replace(base, repo=repo, object_id=object_id)


def _upload_claims(
    base: FileLinkClaims, payload: SignedPayload
) -> FileLinkClaims | None:
    filename, size, conflict = _text(payload, "f"), payload.get("s"), payload.get("c")
    if filename is None or not isinstance(size, int) or size < 0:
        return None
    if conflict not in ("rename", "replace"):
        return None
    return replace(base, filename=filename, size=size, conflict=conflict)


def _read_claims(base: FileLinkClaims, payload: SignedPayload) -> FileLinkClaims | None:
    del payload  # A read link carries nothing beyond the common fields.
    return base


_CLAIMS = {"read": _read_claims, "blob": _blob_claims, "upload": _upload_claims}


def _base_claims(
    payload: SignedPayload, operation: FileOperation, now: float | None
) -> FileLinkClaims | None:
    """Return the claims every operation shares, or None when they do not hold."""
    if payload.get("o") != _CODES[operation]:
        return None
    user_id, expires_at = payload.get("u"), payload.get("e")
    if not isinstance(user_id, int) or not isinstance(expires_at, int):
        return None
    if expires_at <= int(time.time() if now is None else now):
        return None
    organization_id = _text(payload, "g")
    workspace_id = _text(payload, "w")
    path = _text(payload, "p")
    if organization_id is None or workspace_id is None or path is None:
        return None
    return FileLinkClaims(
        operation, user_id, organization_id, workspace_id, path, expires_at
    )


def verify_token(
    token: str, operation: FileOperation, *, now: float | None = None
) -> FileLinkClaims | None:
    """Return the claims of a valid, unexpired token for *operation*."""
    try:
        payload: JsonValue = signing.Signer(salt=_SALT).unsign_object(token)
    except (signing.BadSignature, ValueError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    base = _base_claims(payload, operation, now)
    return None if base is None else _CLAIMS[operation](base, payload)
