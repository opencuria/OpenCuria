"""A client of the REST API in front of a real execution worker.

The endpoints run as in production: they submit requests to an execution worker,
here one of the same event loop.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock

from asgiref.sync import ThreadSensitiveContext
from django.test import AsyncClient

from apps.accounts.models import APIKey, APIKeyPermission
from apps.harness.execution.commands import HarnessCommandClient, RemoteHarnessService
from apps.harness.execution.worker import ExecutionWorker
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.services import HarnessService
from common.utils import generate_api_token, hash_token
from tests.apps.harness.execution.commands_fixtures import HeldProvider, worker_for
from tests.apps.harness.support.helpers import poll_until


def live_service(provider: HeldProvider) -> HarnessService:
    return HarnessService(provider_factory=lambda _org: provider, emit=AsyncMock())


def live_worker(provider: HeldProvider) -> ExecutionWorker:
    return worker_for(live_service(provider))


@dataclass
class Phone:
    """A client of the REST API and the execution worker behind it."""

    headers: dict[str, str]
    workspace_id: uuid.UUID
    provider: HeldProvider
    worker: ExecutionWorker

    async def restart_worker(self) -> None:
        self.worker = live_worker(self.provider)
        await self.worker.start()

    async def request(self, method: str, path: str, **body: Any) -> Any:
        # A thread of its own, as every request has in production: the middleware
        # blocks it while the worker needs the test's.
        async with asyncio.timeout(10), ThreadSensitiveContext():
            return await AsyncClient().generic(
                method,
                f"/api/v1/{path}",
                data=json.dumps(body),
                content_type="application/json",
                headers=self.headers,
            )

    async def post(self, path: str, **body: Any) -> Any:
        return await self.request("POST", path, **body)

    async def create(self, message_id: uuid.UUID | None, **body: Any) -> Any:
        return await self.post(
            f"workspaces/{self.workspace_id}/harness/sessions/",
            prompt="hello",
            model="fake-model",
            client_message_id=str(message_id) if message_id else None,
            **body,
        )

    async def chat(self) -> uuid.UUID:
        """Start a chat whose first turn has ended."""
        self.provider.release.set()
        created = await self.create(None)
        assert created.status_code == 201, created.content
        chat = uuid.UUID(created.json()["id"])
        await self.idle(chat)
        self.provider.release.clear()
        self.provider.entered.clear()
        return chat

    async def send(
        self, chat: uuid.UUID, action: str, message_id: uuid.UUID, **body: Any
    ) -> Any:
        return await self.post(
            f"harness/sessions/{chat}/{action}",
            **{"prompt": "again", "client_message_id": str(message_id), **body},
        )

    async def idle(self, chat: uuid.UUID) -> None:
        async def is_idle() -> bool:
            return (await HarnessSession.objects.aget(id=chat)).status == "idle"

        await poll_until(is_idle)

    async def end_turn(self, chat: uuid.UUID) -> None:
        """Let the provider answer and wait until the chat is idle."""
        await asyncio.wait_for(self.provider.entered.wait(), 3)
        self.provider.release.set()
        await self.idle(chat)

    async def prompts(self, chat: uuid.UUID) -> list[str]:
        sent = HarnessMessage.objects.filter(session_id=chat, role="user")
        return [message.content async for message in sent.order_by("created_at")]


def remote_service(provider: HeldProvider) -> RemoteHarnessService:
    """The harness service of an API process whose worker answers at once."""
    return RemoteHarnessService(
        live_service(provider),
        client=HarnessCommandClient(interval=0.001, liveness_interval=0.05),
    )


def key_headers(
    setup: dict[str, Any], *permissions: APIKeyPermission
) -> dict[str, str]:
    """The headers of the owner's API key with these permissions."""
    token = generate_api_token()
    APIKey.objects.create(
        user=setup["owner"],
        name="phone",
        key_hash=hash_token(token),
        key_prefix=token[:12],
        permissions=[permission.value for permission in permissions],
    )
    return {"X-API-Key": token, "X-Organization-Id": str(setup["org"].id)}
