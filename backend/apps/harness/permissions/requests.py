"""What permission and question requests have in common: one answer, used once.

The database holds the answer. The first one counts, whoever gives it, and the
run that asked uses it once; another worker may meanwhile have continued that
run.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from functools import partial
from typing import Any, NotRequired, TypedDict, TypeVar

from django.db import transaction
from django.db.models import Model, Q, QuerySet
from django.utils import timezone

from common.wake_signals import wake_signals
from common.write_fence import fenced_write, hold_write_fence

_Request = TypeVar("_Request", bound=Model)


class NewRequest(TypedDict):
    """The call that asks and where it runs."""

    #: Organization of the session (required).
    organization_id: uuid.UUID
    #: Session whose run asks (required).
    session_id: uuid.UUID
    #: Workspace of the session; absent: None.
    workspace_id: NotRequired[uuid.UUID | None]
    #: Assistant message of the call; absent: None.
    message_id: NotRequired[uuid.UUID | None]
    #: Tool call that asked; absent: "".
    call_id: NotRequired[str]
    #: The id of a request that must not be created twice; absent: a new one.
    id: NotRequired[uuid.UUID]


def answered_signal(request_id: uuid.UUID) -> str:
    """Name the wake signal of whoever waits for the answer of a request."""
    return f"harness-request-answered:{request_id}"


def store_request(
    requests: QuerySet[_Request], request: NewRequest, **content: object
) -> _Request:
    """Store a pending request; one whose ``id`` exists is returned as it is."""
    with fenced_write():
        stored, _ = requests.get_or_create(
            id=request.get("id") or uuid.uuid4(),
            defaults={
                "organization_id": request["organization_id"],
                "workspace_id": request.get("workspace_id"),
                "session_id": request["session_id"],
                "message_id": request.get("message_id"),
                "call_id": request.get("call_id", ""),
                **content,
            },
        )
    return stored


def list_repeatable_requests(
    requests: QuerySet[Any], call_id: str, content: Q
) -> list[Any]:
    """Return the requests that a repeated call may have made, its own first.

    A call keeps its ID; engines that repeat it under a new one are matched by
    the *content* they ask for. Used answers belong to the call that used them.
    """
    own = Q(call_id=call_id) if call_id else Q()
    unused = requests.filter(own | content, consumed_at__isnull=True)
    return sorted(unused.order_by("created_at"), key=lambda row: row.call_id != call_id)


def settle_request(
    requests: QuerySet[Any], request_id: uuid.UUID, **answer: object
) -> bool:
    """Store the first answer of a pending request; wake who waits for it.

    Returns False when the request is gone or was answered before.
    """
    with transaction.atomic():
        hold_write_fence()
        settled = requests.filter(id=request_id, status="pending").update(
            resolved_at=timezone.now(), **answer
        )
        if settled:
            transaction.on_commit(
                partial(wake_signals().notify, answered_signal(request_id))
            )
    return bool(settled)


def consume_request(
    requests: QuerySet[Any], request_id: uuid.UUID, at: datetime
) -> bool:
    """Use the answer of a request; False when it has none or was used before.

    Whoever repeats the call with the same *at* uses the answer still once.
    """
    unused = Q(consumed_at__isnull=True) | Q(consumed_at=at)
    with fenced_write():
        used = (
            requests.filter(unused, id=request_id)
            .exclude(status="pending")
            .update(consumed_at=at)
        )
    return bool(used)
