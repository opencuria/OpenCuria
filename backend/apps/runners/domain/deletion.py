"""The identity of an image deletion target."""

from __future__ import annotations

import uuid
from dataclasses import dataclass


@dataclass(frozen=True)
class DeletionTarget:
    """The organization-scoped object a deletion request is about.

    ``kind`` is ``image``, ``assignment``, ``definition`` or ``captured_image``.
    """

    organization_id: uuid.UUID
    kind: str
    target_id: uuid.UUID
