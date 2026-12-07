"""Publishing helpers shared by the published-app service and REST tests."""

from __future__ import annotations

import hashlib

from asgiref.sync import async_to_sync

from apps.mobile_apps.services.published_apps import AppService, PublishRequest
from tests.apps.mobile_apps.conftest import AppWorld, FakeReader, build_files


def publish(world: AppWorld, owner=None, notes: str = "", **build):
    files, package = build_files(**build)
    reader = FakeReader(files, package)
    result = async_to_sync(AppService(reader=reader).publish)(
        PublishRequest(
            owner_id=(owner or world.owner).id,
            organization_id=world.org.id,
            workspace_id=world.workspace.id,
            project_path="/workspace/todo",
            notes=notes,
        )
    )
    assert reader.calls == [(world.workspace.id, "/workspace/todo", "dist")]
    return result


def body(response) -> bytes:
    """Read a streamed file response the way the ASGI handler does."""
    assert response.is_async  # Sync iterators are buffered whole under ASGI.

    async def read() -> bytes:
        return b"".join([chunk async for chunk in response.streaming_content])

    return async_to_sync(read)()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
