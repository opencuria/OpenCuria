"""Provision the pinned Claude CLI in the workspace."""

from __future__ import annotations

import uuid

from claude_agent_sdk import __version__ as sdk_version

from apps.harness.access.guest import guest_of
from apps.harness.engines.catalog import (
    CLAUDE_AGENT_SDK_VERSION,
    CLAUDE_CODE_CLI_VERSION,
)
from apps.harness.json_types import is_object

from .engine_base import ClaudeEngineBase


class ClaudeInstallation(ClaudeEngineBase):
    """The CLI and SDK versions :class:`ClaudeEngine` runs."""

    @staticmethod
    def _sdk_version() -> str:
        """Return the installed SDK version, rejecting a mismatched runtime."""
        if sdk_version != CLAUDE_AGENT_SDK_VERSION:
            raise RuntimeError(
                "Claude SDK version mismatch: "
                f"expected {CLAUDE_AGENT_SDK_VERSION}, got {sdk_version}"
            )
        return sdk_version

    async def _ensure_cli(self) -> str:
        """Provision the pinned Claude executable through the runner boundary."""
        try:
            workspace_id = uuid.UUID(str(self.accessor.workspace_id))
        except (ValueError, AttributeError):
            raise RuntimeError(
                "Claude runtime provisioning requires a workspace UUID"
            ) from None
        result = await self._provision_cli(workspace_id)
        if not is_object(result) or result.get("ok") is not True:
            raise RuntimeError("Claude Code runtime provisioning failed")
        path = str(result.get("path") or "")
        expected = guest_of(self.accessor).artifact_executable(
            f"/opt/opencuria/runtimes/claude-agent/{CLAUDE_CODE_CLI_VERSION}", "claude"
        )
        if path != expected:
            raise RuntimeError("Runner returned an invalid Claude Code runtime path")
        return path

    async def _provision_cli(self, workspace_id: uuid.UUID) -> object:
        """Ask the injected ensurer, else the accessor, for the CLI artifact."""
        if self._artifact_ensurer is not None:
            return await self._artifact_ensurer(
                workspace_id, "claude-agent", CLAUDE_CODE_CLI_VERSION
            )
        ensure = getattr(self.accessor, "ensure_runtime_artifact", None)
        if ensure is None:
            raise RuntimeError("Workspace accessor cannot provision Claude Code")
        provisioned: object = await ensure("claude-agent", CLAUDE_CODE_CLI_VERSION)
        return provisioned
