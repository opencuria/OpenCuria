"""Persistence for organization provider, agent and model configuration."""

from __future__ import annotations

import uuid

from django.utils import timezone

from apps.harness.models.agent_settings import (
    AgentConfig,
    ComputerUseConfig,
    RecentModel,
    SubagentConfig,
)
from apps.harness.models.provider_accounts import ProviderConfig


class ProviderConfigRepository:
    """Data access for ProviderConfig records."""

    @staticmethod
    def get_by_org(org_id: uuid.UUID) -> ProviderConfig | None:
        """Fetch the provider config for an organization."""
        return ProviderConfig.objects.filter(organization_id=org_id).first()

    @staticmethod
    def get_by_id(config_id: uuid.UUID) -> ProviderConfig | None:
        """Fetch a provider config by ID."""
        return ProviderConfig.objects.filter(id=config_id).first()

    @staticmethod
    def create(
        *,
        organization_id: uuid.UUID,
        small_model: str = "",
        small_effort: str = "",
        speech_model: str = "",
        voice_cleanup_model: str = "",
    ) -> ProviderConfig:
        """Create a provider config for an organization."""
        return ProviderConfig.objects.create(
            organization_id=organization_id,
            small_model=small_model,
            small_effort=small_effort,
            speech_model=speech_model,
            voice_cleanup_model=voice_cleanup_model,
        )

    @staticmethod
    def update(
        config: ProviderConfig,
        *,
        small_model: str | None = None,
        small_effort: str | None = None,
        speech_model: str | None = None,
        voice_cleanup_model: str | None = None,
    ) -> ProviderConfig:
        """Update provider config fields."""
        update_fields = ["updated_at"]
        if small_model is not None:
            config.small_model = small_model
            update_fields.append("small_model")
        if small_effort is not None:
            config.small_effort = small_effort
            update_fields.append("small_effort")
        if speech_model is not None:
            config.speech_model = speech_model
            update_fields.append("speech_model")
        if voice_cleanup_model is not None:
            config.voice_cleanup_model = voice_cleanup_model
            update_fields.append("voice_cleanup_model")
        config.save(update_fields=update_fields)
        return config


class AgentConfigRepository:
    """Data access for AgentConfig records."""

    @staticmethod
    def get_by_org_agent(org_id: uuid.UUID, agent: str) -> AgentConfig | None:
        """Fetch one agent config for an organization."""
        return AgentConfig.objects.filter(organization_id=org_id, agent=agent).first()

    @staticmethod
    def list_by_org(org_id: uuid.UUID) -> list[AgentConfig]:
        """List all agent configs for an organization."""
        return list(
            AgentConfig.objects.filter(organization_id=org_id).order_by("agent")
        )

    @staticmethod
    def upsert(
        org,
        agent: str,
        *,
        model: str = "",
        effort: str = "",
        inherit_model: bool = False,
        effort_strategy: str = "fixed",
    ) -> AgentConfig:
        """Create or update the agent config for an org+agent."""
        org_id = getattr(org, "id", org)
        config, _ = AgentConfig.objects.update_or_create(
            organization_id=org_id,
            agent=agent,
            defaults={
                "model": model,
                "effort": effort,
                "inherit_model": inherit_model,
                "effort_strategy": effort_strategy,
            },
        )
        return config


class ComputerUseConfigRepository:
    """Data access for ComputerUseConfig records."""

    @staticmethod
    def get_by_org(org_id: uuid.UUID) -> ComputerUseConfig | None:
        """Fetch the computer-use config for an organization."""
        return ComputerUseConfig.objects.filter(organization_id=org_id).first()

    @staticmethod
    def create(*, organization_id: uuid.UUID, **fields: object) -> ComputerUseConfig:
        """Create the computer-use config row for an organization."""
        return ComputerUseConfig.objects.create(
            organization_id=organization_id,
            **fields,  # type: ignore[arg-type]
        )

    @staticmethod
    def update(config: ComputerUseConfig, **fields: object) -> ComputerUseConfig:
        """Update computer-use config fields (only provided fields)."""
        update_fields = ["updated_at"]
        for name, value in fields.items():
            setattr(config, name, value)
            update_fields.append(name)
        config.save(update_fields=update_fields)
        return config


class SubagentConfigRepository:
    """Data access for org-wide subagent depth configuration."""

    @staticmethod
    def get_by_org(org_id: uuid.UUID) -> SubagentConfig | None:
        """Fetch the subagent config for an organization."""
        return SubagentConfig.objects.filter(organization_id=org_id).first()

    @staticmethod
    def upsert(org_id: uuid.UUID, max_depth: int) -> SubagentConfig:
        """Create or update the organization's subagent depth."""
        row, _ = SubagentConfig.objects.update_or_create(
            organization_id=org_id, defaults={"max_depth": max_depth}
        )
        return row


class RecentModelRepository:
    """Data access for per-user recent composer models (LRU, org-scoped)."""

    #: Server-side cap; the UI shows the first 6.
    MAX_ENTRIES = 10

    @staticmethod
    def list_by_user(org_id: uuid.UUID, user_id: object) -> list[RecentModel]:
        """List recent models for an org user, newest first."""
        return list(
            RecentModel.objects.filter(
                organization_id=org_id,
                user_id=user_id,
            ).order_by("-last_used_at", "-created_at")[
                : RecentModelRepository.MAX_ENTRIES
            ]
        )

    @staticmethod
    def record_usage(
        org_id: uuid.UUID,
        user,
        *,
        model: str,
        effort: str = "",
        harness_id: str = "native",
        mode: str = "build",
    ) -> RecentModel | None:
        """Upsert one recent-model row (LRU); ignore blank model ids.

        Oldest rows beyond MAX_ENTRIES are pruned so the table stays small.
        """
        model_id = (model or "").strip()
        if not model_id:
            return None
        effort_token = (effort or "").strip().lower()
        org_pk = getattr(org_id, "id", org_id)
        row, _ = RecentModel.objects.update_or_create(
            organization_id=org_pk,
            user_id=getattr(user, "id", user),
            model=model_id[:255],
            defaults={
                "effort": effort_token[:50],
                "harness_id": harness_id,
                "mode": mode,
            },
        )
        # Bump recency explicitly after updating the saved selection.
        RecentModel.objects.filter(pk=row.pk).update(last_used_at=timezone.now())
        row.refresh_from_db()
        # Prune overflow (keep newest MAX_ENTRIES).
        keep_ids = list(
            RecentModel.objects.filter(
                organization_id=org_pk,
                user_id=getattr(user, "id", user),
            )
            .order_by("-last_used_at", "-created_at")
            .values_list("id", flat=True)[: RecentModelRepository.MAX_ENTRIES]
        )
        RecentModel.objects.filter(
            organization_id=org_pk,
            user_id=getattr(user, "id", user),
        ).exclude(id__in=keep_ids).delete()
        return row
