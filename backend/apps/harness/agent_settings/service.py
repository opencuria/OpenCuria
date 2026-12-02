"""
Service layer for the harness provider configuration.

Handles org-wide small-model defaults and resolves account-bound
provider adapters via :class:`~apps.harness.provider_accounts.resolver.ProviderResolver`.
"""

from __future__ import annotations

import uuid
from typing import Any

import structlog

from apps.harness.agents.definitions import AGENT_DEFINITIONS
from apps.harness.constants import DEFAULT_MAX_DEPTH, MAX_SUBAGENT_DEPTH
from apps.harness.models.agent_settings import RecentModel
from apps.harness.models.provider_accounts import ProviderConfig
from apps.harness.provider_accounts.catalog import (
    clear_models_cache,
    list_merged_provider_models,
    selected_catalog_connections,
)
from apps.harness.provider_accounts.resolver import ProviderResolver
from apps.harness.provider_accounts.service import ProviderAccountService
from apps.harness.providers.model_ref import namespaced_model_id, parse_model_ref
from apps.harness.providers.models_catalog import (
    ProviderModel,
    normalize_reasoning_effort,
)
from apps.harness.repositories.agent_settings import (
    AgentConfigRepository,
    ComputerUseConfigRepository,
    ProviderConfigRepository,
    RecentModelRepository,
    SubagentConfigRepository,
)
from apps.organizations.services import OrganizationService
from common.exceptions import NotFoundError

log = structlog.get_logger(__name__)


CONFIGURABLE_AGENTS = ("build", "plan", "general", "explore", "computeruse")
PRIMARY_AGENTS = ("build", "plan")
VALID_EFFORT_STRATEGIES = ("fixed", "inherit", "lowest", "medium", "highest")


class AgentConfigService:
    """Business logic for per-agent model/effort configuration."""

    def __init__(
        self,
        repository: type[AgentConfigRepository] | None = None,
    ) -> None:
        self.repository = repository or AgentConfigRepository
        self.organizations = OrganizationService()

    def list_configs(self, org_id: uuid.UUID) -> list[dict[str, Any]]:
        """Return one row per configurable agent with stored values or defaults."""
        stored = {row.agent: row for row in self.repository.list_by_org(org_id)}
        rows: list[dict[str, Any]] = []
        for name in CONFIGURABLE_AGENTS:
            definition = AGENT_DEFINITIONS[name]
            row = stored.get(name)
            if definition.mode == "primary":
                rows.append(
                    {
                        "agent": name,
                        "mode": definition.mode,
                        "description": definition.description,
                        "model": (row.model if row else "") or "",
                        "effort": (row.effort if row else "") or "",
                        "inherit_model": False,
                        "effort_strategy": "fixed",
                    }
                )
            else:
                rows.append(
                    {
                        "agent": name,
                        "mode": definition.mode,
                        "description": definition.description,
                        "model": (row.model if row else "") or "",
                        "effort": (row.effort if row else "") or "",
                        "inherit_model": row.inherit_model if row else True,
                        "effort_strategy": (row.effort_strategy if row else "inherit"),
                    }
                )
        return rows

    def configs_by_agent(self, org_id: uuid.UUID) -> dict[str, dict[str, Any]]:
        """Return the configured rows keyed by agent name (best-effort)."""
        try:
            return {str(row.get("agent", "")): row for row in self.list_configs(org_id)}
        except Exception:
            return {}

    def defaults_for(self, org_id: uuid.UUID, agent_name: str) -> dict[str, Any]:
        """Return model/effort defaults for *agent_name* (best-effort).

        Keys: ``model``, ``effort``, ``inherit_model``, ``effort_strategy``.
        Missing rows fall back to ``""``/inherit for subagents.
        """
        agent = (agent_name or "").strip().lower() or "build"
        row = self.configs_by_agent(org_id).get(agent)
        if row is None:
            return {
                "model": "",
                "effort": "",
                "inherit_model": True,
                "effort_strategy": "inherit",
            }
        return {
            "model": str(row.get("model") or "").strip(),
            "effort": normalize_reasoning_effort(str(row.get("effort") or "")),
            "inherit_model": bool(row.get("inherit_model", False)),
            "effort_strategy": str(row.get("effort_strategy") or "fixed").strip()
            or "fixed",
        }

    def save_configs(
        self, org_id: uuid.UUID, items: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Validate and upsert per-agent configs, then return the list view."""
        org = self.organizations.require_organization(org_id)
        for item in items:
            agent = str(item.get("agent") or "").strip().lower()
            if agent not in CONFIGURABLE_AGENTS:
                raise ValueError(f"Unknown agent '{item.get('agent')}'")
            model = str(item.get("model") or "").strip()
            effort = str(item.get("effort") or "").strip()
            inherit_model = bool(item.get("inherit_model", False))
            effort_strategy = str(item.get("effort_strategy") or "fixed").strip()
            if effort_strategy not in VALID_EFFORT_STRATEGIES:
                raise ValueError(
                    f"Invalid effort_strategy '{effort_strategy}' for '{agent}'"
                )
            if agent in PRIMARY_AGENTS:
                inherit_model = False
                effort_strategy = "fixed"
                effort = normalize_reasoning_effort(effort)
            else:
                if inherit_model:
                    model = ""
                    effort = ""
                    if effort_strategy == "fixed":
                        effort_strategy = "inherit"
                else:
                    effort_strategy = "fixed"
                    effort = normalize_reasoning_effort(effort)
            self.repository.upsert(
                org,
                agent,
                model=model,
                effort=effort,
                inherit_model=inherit_model,
                effort_strategy=effort_strategy,
            )
            log.info("agent_config_saved", organization_id=str(org_id), agent=agent)
        return self.list_configs(org_id)


class SubagentConfigService:
    """Read and persist org-wide maximum subagent nesting depth."""

    def __init__(
        self, repository: type[SubagentConfigRepository] | None = None
    ) -> None:
        self.repository = repository or SubagentConfigRepository
        self.organizations = OrganizationService()

    def get_or_default(self, org_id: uuid.UUID) -> dict[str, int]:
        """Return the configured depth or defaults without creating a row."""
        row = self.repository.get_by_org(org_id)
        return {"max_depth": row.max_depth if row else DEFAULT_MAX_DEPTH}

    def save_config(self, org_id: uuid.UUID, max_depth: int) -> dict[str, int]:
        """Validate and upsert depth for an existing organization."""
        if type(max_depth) is not int or not 1 <= max_depth <= MAX_SUBAGENT_DEPTH:
            raise ValueError(f"max_depth must be an integer in 1..{MAX_SUBAGENT_DEPTH}")
        self.organizations.require_organization(org_id)
        row = self.repository.upsert(org_id, max_depth)
        return {"max_depth": row.max_depth}


class ComputerUseConfigService:
    """Validate the existing organization-scoped computer-use settings."""

    DEFAULTS = {
        "max_steps": 15,
        "enable_recording": False,
        "screenshot_max_dimension": 2400,
    }

    def __init__(self, repository=None) -> None:
        self.repository = repository or ComputerUseConfigRepository
        self.organizations = OrganizationService()

    def get_or_default(self, org_id: uuid.UUID) -> dict[str, Any]:
        """Read the settings without creating a database row."""
        row = self.repository.get_by_org(org_id)
        return {
            name: getattr(row, name) if row else default
            for name, default in self.DEFAULTS.items()
        }

    def save_config(self, org_id: uuid.UUID, values: dict[str, Any]) -> dict[str, Any]:
        """Merge a validated partial update over the current configuration."""
        if set(values) - self.DEFAULTS.keys():
            raise ValueError("Unknown computer-use setting")
        merged = {**self.get_or_default(org_id), **values}
        for name, minimum, maximum in (
            ("max_steps", 1, 1000),
            ("screenshot_max_dimension", 320, 7680),
        ):
            value = merged[name]
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not minimum <= value <= maximum
            ):
                raise ValueError(f"{name} must be an integer in {minimum}..{maximum}")
        if not isinstance(merged["enable_recording"], bool):
            raise ValueError("enable_recording must be a boolean")
        self.organizations.require_organization(org_id)
        row = self.repository.get_by_org(org_id)
        if row is None:
            self.repository.create(organization_id=org_id, **merged)
        else:
            self.repository.update(row, **merged)
        return merged


class ProviderConfigService:
    """Business logic for org-wide helper-model configuration."""

    def __init__(
        self,
        repository: type[ProviderConfigRepository] | None = None,
    ) -> None:
        self.repository = repository or ProviderConfigRepository

    def save_config(
        self,
        *,
        organization_id: uuid.UUID,
        small_model: str = "",
        small_effort: str = "",
        speech_model: str | None = None,
        voice_cleanup_model: str | None = None,
    ) -> ProviderConfig:
        """Create or update helper-model defaults; preserve omitted voice choices."""
        existing = self.repository.get_by_org(organization_id)

        if existing is None:
            config = self.repository.create(
                organization_id=organization_id,
                small_model=small_model.strip(),
                small_effort=small_effort.strip(),
                speech_model=(speech_model or "").strip(),
                voice_cleanup_model=(voice_cleanup_model or "").strip(),
            )
            log.info("provider_config_created", organization_id=str(organization_id))
        else:
            config = self.repository.update(
                existing,
                small_model=small_model.strip(),
                small_effort=small_effort.strip(),
                speech_model=speech_model.strip() if speech_model is not None else None,
                voice_cleanup_model=(
                    voice_cleanup_model.strip()
                    if voice_cleanup_model is not None
                    else None
                ),
            )
            log.info("provider_config_updated", organization_id=str(organization_id))

        clear_models_cache(str(organization_id))
        return config

    def find_config(self, organization_id: uuid.UUID) -> ProviderConfig | None:
        """Return the provider config for an organization, or None if unset."""
        return self.repository.get_by_org(organization_id)

    def get_config(self, organization_id: uuid.UUID) -> ProviderConfig:
        """Return the provider config for an organization or raise."""
        config = self.find_config(organization_id)
        if config is None:
            raise NotFoundError("ProviderConfig", str(organization_id))
        return config

    def build_resolver(
        self,
        organization_id: uuid.UUID,
        *,
        user_id: int,
        account_ids: dict[str, str] | None = None,
        on_account_used: Any | None = None,
    ) -> ProviderResolver:
        """Build a resolver for the user's active or answer-frozen accounts."""
        return ProviderResolver(
            organization_id,
            user_id=user_id,
            account_ids=account_ids,
            on_account_used=on_account_used,
        )

    def list_models(
        self,
        organization_id: uuid.UUID,
        *,
        user_id: int,
        account_ids: dict[str, str] | None = None,
    ) -> list[ProviderModel]:
        """List models offered by precisely the selected accounts."""
        if not selected_catalog_connections(organization_id, user_id, account_ids):
            raise NotFoundError("ProviderConnection", str(organization_id))
        return list_merged_provider_models(
            organization_id=organization_id,
            user_id=user_id,
            account_ids=account_ids,
        )

    def find_model(
        self,
        organization_id: uuid.UUID,
        model_id: str,
        *,
        user_id: int | None = None,
        account_ids: dict[str, str] | None = None,
    ) -> ProviderModel | None:
        """Return the catalog entry for a plain or namespaced id (best-effort)."""
        try:
            models = self.list_models(
                organization_id, user_id=user_id, account_ids=account_ids
            )
        except Exception:
            return None
        target = (model_id or "").strip()
        candidates = {target, namespaced_model_id(target)}
        return next((model for model in models if model.id in candidates), None)

    def model_limits(
        self,
        organization_id: uuid.UUID,
        model_id: str,
        user_id: int | None = None,
        account_ids: dict[str, str] | None = None,
    ) -> tuple[int, int]:
        """Return ``(context_length, max_output_tokens)``; zeros when unknown."""
        model = self.find_model(
            organization_id, model_id, user_id=user_id, account_ids=account_ids
        )
        if model is None:
            return 0, 0
        return model.context_length, model.max_output_tokens

    def model_efforts(
        self,
        organization_id: uuid.UUID,
        model_id: str,
        user_id: int | None = None,
        account_ids: dict[str, str] | None = None,
    ) -> list[str]:
        """Return the catalog reasoning efforts of *model_id*; empty when unknown."""
        model = self.find_model(
            organization_id, model_id, user_id=user_id, account_ids=account_ids
        )
        return list(getattr(model, "reasoning_efforts", None) or [])

    def provider_connected_for_model(
        self,
        organization_id: uuid.UUID,
        model: str,
        *,
        user_id: int,
        account_ids: dict[str, str] | None = None,
    ) -> str:
        """Validate a provider against the caller's selected/frozen account."""
        provider_id, _ = parse_model_ref(model)
        account_service = ProviderAccountService()
        account_id = (account_ids or {}).get(provider_id)
        if account_ids is not None:
            connection = (
                account_service.get_account(organization_id, user_id, account_id)
                if account_id is not None
                else None
            )
        else:
            connection = account_service.selected_accounts(
                organization_id, user_id
            ).get(provider_id)
        if connection is None or connection.provider != provider_id:
            raise ValueError(f"Provider '{provider_id}' is not connected")
        return provider_id


class RecentModelService:
    """Per-user recently used composer models (LRU, org-scoped)."""

    def __init__(self, repository: type[RecentModelRepository] | None = None) -> None:
        self.repository = repository or RecentModelRepository

    def list_for_user(self, org_id: uuid.UUID, user_id: object) -> list[RecentModel]:
        """Return the user's recent models, newest first."""
        return self.repository.list_by_user(org_id, user_id)

    def record_usage(
        self,
        org_id: uuid.UUID,
        user,
        *,
        model: str,
        effort: str = "",
        harness_id: str = "native",
        mode: str = "build",
    ) -> RecentModel | None:
        """Record one used model; None when the model id is blank."""
        return self.repository.record_usage(
            org_id, user, model=model, effort=effort, harness_id=harness_id, mode=mode
        )
