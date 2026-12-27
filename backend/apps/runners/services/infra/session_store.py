"""Store generation-fenced desktop observations."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from common.generated.realtime_frontend import DesktopSummary

if TYPE_CHECKING:
    from apps.runners.services.session_state import (
        DesktopIncarnation,
        DesktopInfo,
        InteractiveSessionState,
    )


@dataclass(frozen=True)
class DesktopObservation:
    """A heartbeat's desktop report, fenced by runner epoch and generation."""

    #: The runner's desktop state, or None/empty when it saw no desktop.
    desktop: Mapping[str, object] | None
    epoch: str
    generation: int | None
    #: Whether the runner still tracks a desktop session it could not probe.
    session_tracked: bool


def _supersedes(
    current: DesktopIncarnation | None,
    runner_id: str,
    epoch: str,
    generation: int,
) -> bool:
    """Tell whether an incarnation replaces the remembered one outright."""
    return (
        current is None
        or current[0] != runner_id
        or current[1] != epoch
        or generation > current[2]
    )


class SessionStoreService:
    """Desktop session cache with explicitly supplied collaborators."""

    def __init__(
        self,
        *,
        state: InteractiveSessionState,
    ) -> None:
        """Compose this service without inheriting sibling behavior or state."""
        self.state = state

    def set_runner_epochs(self, runner_id: str, *, desktop: str, process: str) -> None:
        """Set the epochs an authenticated runner registered with.

        The desktop epoch outlives the runner process, and so do the counted
        generations. Its first report is believed all the same: a runner whose
        state was restored from an older copy counts from there on.
        """
        state = self.state
        if state.runner_processes.get(runner_id) != process:
            state.runner_processes[runner_id] = process
            for workspace_id, version in list(state.desktop_versions.items()):
                if version[0] == runner_id:
                    del state.desktop_versions[workspace_id]
        state.runner_epochs[runner_id] = desktop

    def note_desktop_report(self, runner_id: str, sid: str) -> None:
        """Remember that a runner told all its desktops on its session *sid*.

        What it told before its registration was read is dropped as unknown and
        counts for nothing.
        """
        if runner_id in self.state.runner_epochs:
            self.state.desktop_reports[runner_id] = sid

    def knows_desktops(self, runner_id: str, sid: str) -> bool:
        """Whether no desktop here means that the runner on *sid* has none.

        A process that just started, or one whose runner is still connected to
        the process it replaces, has not been told yet.
        """
        return self.state.desktop_reports.get(runner_id) == sid

    def get_desktop_info(self, workspace_id: str) -> DesktopInfo | None:
        """Get cached desktop session info if the runner reported one active."""
        return self.state.desktops.get(workspace_id)

    @staticmethod
    def _normalize_desktop_state(desktop_state: Mapping[str, object]) -> DesktopInfo:
        """Select the current runner's complete desktop state for the cache."""
        return {
            key: desktop_state[key]
            for key in (
                "port",
                "guest_ip",
                "viewer",
                "computer_use",
                "mcp",
                "holder_count",
                "generation",
                "epoch",
            )
        }

    def desktop_public_summary(self, workspace_id: str) -> DesktopSummary:
        """Expose aggregate process state, never individual lease identities."""
        state = self.get_desktop_info(workspace_id) or {}
        summary: DesktopSummary = {
            "viewer_held": bool(state.get("viewer")),
            "mcp_active": bool(state.get("mcp")),
            "holder_count": int(state.get("holder_count", 0)),
        }
        if "generation" in state:
            summary["generation"] = state["generation"]
        if "epoch" in state:
            summary["epoch"] = state["epoch"]
        return summary

    def record_active_desktop(
        self,
        workspace_id: str,
        desktop_state: Mapping[str, object],
        *,
        runner_id: str,
    ) -> bool:
        """Persist backend desktop state unless it predates a fenced update."""
        normalized = self._normalize_desktop_state(desktop_state)
        if self.desktop_state_is_stale(
            workspace_id,
            epoch=normalized["epoch"],
            generation=normalized["generation"],
            runner_id=runner_id,
        ):
            return False
        self.state.desktops[workspace_id] = normalized
        self.state.desktop_runners[workspace_id] = runner_id
        self.remember_desktop_state(
            workspace_id,
            epoch=normalized["epoch"],
            generation=normalized["generation"],
            runner_id=runner_id,
            active=True,
        )
        return True

    def desktop_state_is_stale(
        self,
        workspace_id: str,
        *,
        epoch: str,
        generation: int,
        runner_id: str,
        active: bool = True,
    ) -> bool:
        """Fence stale updates by runner epoch, generation, and stopped state."""
        expected_epoch = self.state.runner_epochs.get(runner_id)
        if (
            not epoch
            or epoch != expected_epoch
            or type(generation) is not int
            or generation < 0
        ):
            return True
        known = self.state.desktop_versions.get(workspace_id)
        if known is None:
            return False
        known_runner, known_epoch, known_generation, known_active = known
        if runner_id != known_runner:
            return False
        if epoch != known_epoch:
            return False
        if generation < known_generation:
            return True
        # A stop at the current incarnation is authoritative and idempotent;
        # a late active announcement must never resurrect a stopped tombstone.
        return generation == known_generation and active and not known_active

    def remember_desktop_state(
        self,
        workspace_id: str,
        *,
        epoch: str,
        generation: int,
        runner_id: str,
        active: bool,
    ) -> None:
        """Remember the latest desktop incarnation, including stopped tombstones."""
        versions = self.state.desktop_versions
        current = versions.get(workspace_id)
        if _supersedes(current, runner_id, epoch, generation) or (
            current is not None and generation == current[2]
        ):
            versions[workspace_id] = (runner_id, epoch, generation, active)

    def sync_desktop_state_from_heartbeat(
        self,
        workspace_id: str,
        observation: DesktopObservation,
        *,
        runner_id: str,
    ) -> None:
        """Reconcile cached desktop state from a generation-fenced heartbeat."""
        desktop_state = observation.desktop
        if not desktop_state and observation.session_tracked:
            # A failed liveness probe cannot prove that a tracked desktop stopped.
            return
        generation = observation.generation
        if generation is None or self.desktop_state_is_stale(
            workspace_id,
            epoch=observation.epoch,
            generation=generation,
            runner_id=runner_id,
            active=bool(desktop_state),
        ):
            return
        if not desktop_state:
            self.remember_desktop_state(
                workspace_id,
                epoch=observation.epoch,
                generation=generation,
                runner_id=runner_id,
                active=False,
            )
            self.cleanup_desktop_state(workspace_id)
            return

        self.record_active_desktop(
            workspace_id,
            desktop_state,
            runner_id=runner_id,
        )

    def cleanup_desktop_state(self, workspace_id: str) -> None:
        """Remove in-memory desktop state for a workspace."""
        self.state.desktops.pop(workspace_id, None)
        self.state.desktop_runners.pop(workspace_id, None)
