"""Engine run settings that are stored now and launched later without the owner.

Scheduled tasks persist an engine, model and reasoning effort and start the run
unattended. This service owns the engine-specific normalization and checks that
the owner can run the selection, so consumers never import engine internals.
Stored settings never bind provider accounts or carry secrets.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Protocol, TypedDict, Unpack

from apps.harness.engines.catalog import (
    ENGINE_IDS,
    normalize_claude_effort,
    normalize_claude_model,
)
from apps.harness.engines.connections import EngineConnectionService
from apps.harness.engines.service import EngineCatalogService
from apps.harness.models.sessions import HarnessSession
from apps.harness.providers.models_catalog import normalize_reasoning_effort
from common.exceptions import AuthenticationError, NotFoundError


class NativeRunReadiness(Protocol):
    """The harness service check that a native run has a usable provider."""

    def validate_provider_for_run(
        self, organization_id: uuid.UUID, session: HarnessSession
    ) -> str:
        """Return the model a run of *session* uses; raise if it cannot run."""
        ...


class ScheduledRunRequest(TypedDict):
    """An unattended run's stored engine selection and its owner's scope.

    Every key is required.
    """

    #: Organization of the task (required).
    organization_id: uuid.UUID
    #: Task owner whose accounts and skills apply (required).
    owner_id: int
    #: Workspace the run uses (required).
    workspace_id: uuid.UUID
    #: Agent mode (required).
    mode: str
    #: Engine id (required).
    harness_id: str
    #: Model reference, "" for Auto (required).
    model: str
    #: Reasoning effort, "" for the default (required).
    reasoning_effort: str
    #: Selected skills (required).
    skill_ids: list[str]


class RunSettingsService:
    """Normalize stored engine settings and check the owner's run readiness."""

    def __init__(self, harness: Callable[[], NativeRunReadiness]) -> None:
        """Resolve the harness lazily; it checks native provider readiness."""
        self._harness = harness

    @staticmethod
    def normalize_harness_id(value: object) -> str:
        """Return the engine id for *value*.

        Raises:
            ValueError: *value* is not ``native``, ``claude`` or ``codex``.
        """
        harness_id = value.strip().lower() if isinstance(value, str) else ""
        if harness_id not in ENGINE_IDS:
            raise ValueError("harness_id must be native, claude or codex")
        return harness_id

    def validate_scheduled(
        self, **request: Unpack[ScheduledRunRequest]
    ) -> tuple[str, str]:
        """Return the model and effort to store once the owner can run them.

        Raises:
            ValueError: The engine, model or effort is invalid, or the owner
                lacks the engine authorization a scheduled run needs.
            NotFoundError: No native provider is connected for the model.
        """
        organization_id = request["organization_id"]
        owner_id = request["owner_id"]
        harness_id = self.normalize_harness_id(request["harness_id"])
        raw_model = request["model"].strip()
        raw_effort = request["reasoning_effort"].strip()

        if harness_id == "native":
            effort = normalize_reasoning_effort(raw_effort)
            validation_session = HarnessSession(
                workspace_id=request["workspace_id"],
                organization_id=organization_id,
                # Provider accounts are personal: validate the owner's selection.
                created_by_id=owner_id,
                mode=request["mode"],
                agent_name=request["mode"],
                model=raw_model,
                reasoning_effort=effort,
                skill_ids=request["skill_ids"],
            )
            self._harness().validate_provider_for_run(
                organization_id, validation_session
            )
            return raw_model, effort

        if harness_id == "codex":
            try:
                normalized_model, effort = EngineCatalogService().validate_codex_config(
                    organization_id, owner_id, raw_model, raw_effort
                )
            except (AuthenticationError, NotFoundError) as exc:
                raise ValueError(
                    "Select a personal ChatGPT or OpenRouter account "
                    "before scheduling Codex tasks"
                ) from exc
            return normalized_model, effort

        normalized_model = normalize_claude_model(raw_model or None)
        effort = normalize_claude_effort(raw_effort or None)
        # Resolve only to verify the owner's personal authorization. The token
        # is never copied into a task or occurrence snapshot; the engine resolves
        # the connection again for each actual run.
        try:
            EngineConnectionService().resolve(organization_id, owner_id)
        except NotFoundError as exc:
            raise ValueError(
                "Connect your personal Claude authorization before scheduling "
                "Claude tasks"
            ) from exc
        return normalized_model, effort
