"""Removes what Claude Code and Codex keep in a workspace of chats that are gone."""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Awaitable, Callable, Collection
from functools import partial

import structlog
from asgiref.sync import sync_to_async
from django.db import DatabaseError

from apps.harness.access.base import ACCESSOR_FAILURES, AccessorFactory
from apps.harness.engines.shared.session_files import remove_orphans
from apps.harness.repositories.sessions import HarnessSessionRepository

log = structlog.get_logger(__name__)


class EngineFolders:
    """Sweeps the folders that external engines keep for the chats of a workspace."""

    def __init__(
        self,
        sessions: type[HarnessSessionRepository],
        accessor_factory: AccessorFactory | None,
        spawn_background: Callable[[Awaitable[None]], object],
    ) -> None:
        """Compare the folders in the workspace with the chats in *sessions*."""
        self._sessions = sessions
        self._accessor_factory = accessor_factory
        self._spawn_background = spawn_background

    def sweep(self, workspace_id: uuid.UUID) -> None:
        """Remove the folders of deleted chats in the background.

        What a workspace keeps that is not running now, the next sweep removes.
        """
        if self._accessor_factory is not None:
            self._spawn_background(self._sweep(self._accessor_factory, workspace_id))

    async def _sweep(
        self, accessor_factory: AccessorFactory, workspace_id: uuid.UUID
    ) -> None:
        async def existing(chats: Collection[uuid.UUID]) -> Collection[uuid.UUID]:
            return await sync_to_async(
                partial(self._sessions.existing_ids, workspace_id, chats)
            )()

        try:
            opened = accessor_factory(str(workspace_id))
            accessor = await opened if inspect.isawaitable(opened) else opened
            removed = await remove_orphans(accessor, existing)
        except (*ACCESSOR_FAILURES, DatabaseError):
            log.info(
                "engine_folders_not_swept",
                workspace_id=str(workspace_id),
                exc_info=True,
                secret_safe=True,
            )
            return
        if removed:
            log.info(
                "engine_folders_removed", workspace_id=str(workspace_id), count=removed
            )
