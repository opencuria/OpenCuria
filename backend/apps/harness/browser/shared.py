"""Start the workspace's shared Chrome that users, Playwright and Computer Use drive.

The runner installs ``opencuria-browser`` on every Linux desktop start: one
profile under ``/workspace/.opencuria/browser`` with DevTools on loopback
port :data:`CDP_PORT`, which the backend reaches through ``open_tcp``.
"""

from __future__ import annotations

from collections.abc import Mapping

from apps.harness.access.base import WorkspaceAccessor
from common.workspace_browser import CDP_PORT, LAUNCHER

__all__ = ["CDP_PORT", "SharedBrowserError", "ensure_shared_browser"]

_ENSURE_TIMEOUT = 45.0


class SharedBrowserError(RuntimeError):
    """The shared browser could not be started."""


async def ensure_shared_browser(
    accessor: WorkspaceAccessor, environment: Mapping[str, str]
) -> None:
    """Start the shared browser on the desktop *environment* unless it runs.

    Raises:
        SharedBrowserError: The launcher is missing or the browser did not
            answer in time.
    """
    result = await accessor.exec_wait(
        [LAUNCHER, "--ensure"], env=dict(environment), timeout=_ENSURE_TIMEOUT
    )
    if result.exit_code != 0:
        raise SharedBrowserError(
            "The workspace browser did not start; restart the desktop and retry"
        )
