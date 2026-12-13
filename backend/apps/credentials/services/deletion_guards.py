"""Deletion guards contributed by the apps built on credentials.

Credentials is a foundational context and never imports its consumers. An
app whose runtime depends on attached credentials (for example workspace
plugins) connects a receiver from its ``AppConfig.ready()`` and reports what
a deletion would break, so dependencies point one way.
"""

from __future__ import annotations

import uuid
from typing import TypedDict

from django.dispatch import Signal
from pydantic import TypeAdapter

from apps.credentials.models import Credential


class CredentialDeletionBlocker(TypedDict):
    """A workspace plugin requirement that still needs a credential.

    Guards may report more metadata; the deletion refusal names these fields.
    """

    workspace_id: str
    plugin_id: str
    key: str


credential_deletion_requested = Signal()
"""Sent with ``credential`` and ``org_id`` before a credential is deleted.

Receivers return a list of :class:`CredentialDeletionBlocker` (never secret
data). Any blocker vetoes the deletion. Receiver errors propagate, so a
failing guard blocks the deletion instead of silently allowing it.
"""

_BLOCKERS = TypeAdapter(list[CredentialDeletionBlocker])


def _blockers(gaps: object) -> list[CredentialDeletionBlocker]:
    """Validate what one guard returned; a malformed answer blocks too."""
    return _BLOCKERS.validate_python(gaps)


def collect_deletion_blockers(
    credential: Credential, *, org_id: uuid.UUID
) -> list[CredentialDeletionBlocker]:
    """Return every blocker the subscribed guards report for *credential*."""
    responses = credential_deletion_requested.send(
        sender=Credential, credential=credential, org_id=org_id
    )
    return [gap for _receiver, gaps in responses for gap in _blockers(gaps)]
