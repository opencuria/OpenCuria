"""Organization agent settings and per-user recent model selections."""

from __future__ import annotations

import uuid

from django.db import models

from apps.harness.constants import DEFAULT_MAX_DEPTH


class AgentEffortStrategy(models.TextChoices):
    """How a subagent derives its reasoning effort."""

    FIXED = "fixed", "Fixed"
    INHERIT = "inherit", "Inherit"
    LOWEST = "lowest", "Lowest"
    MEDIUM = "medium", "Medium"
    HIGHEST = "highest", "Highest"


class AgentConfig(models.Model):
    """Per-agent model/effort config (one row per org+agent)."""

    organization_id: uuid.UUID
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="harness_agent_configs",
        help_text="Owning organization.",
    )
    agent = models.CharField(max_length=64, help_text="Agent name (build, plan, ...).")
    model = models.CharField(max_length=255, default="", blank=True)
    effort = models.CharField(max_length=50, default="", blank=True)
    inherit_model = models.BooleanField(default=False)
    effort_strategy = models.CharField(
        max_length=16,
        choices=AgentEffortStrategy.choices,
        default=AgentEffortStrategy.FIXED,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "harness_agent_config"
        ordering = ["agent"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "agent"],
                name="harness_agent_config_org_agent_uniq",
            ),
        ]

    def __str__(self) -> str:
        """Return a short representation of the config."""
        return f"AgentConfig(org={self.organization_id}, {self.agent})"


class ComputerUseConfig(models.Model):
    """Org-wide desktop runtime settings; model selection stays in AgentConfig."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization_id: uuid.UUID
    organization = models.OneToOneField(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="harness_computer_use_config",
    )
    max_steps = models.PositiveIntegerField(default=15)
    enable_recording = models.BooleanField(default=False)
    screenshot_max_dimension = models.PositiveIntegerField(default=2400)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "harness_computer_use_config"

    def __str__(self) -> str:
        """Return the owning organization without runtime data."""
        return f"ComputerUseConfig(org={self.organization_id})"


class SubagentConfig(models.Model):
    """Org-wide maximum subagent nesting depth (no secrets)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization_id: uuid.UUID
    organization = models.OneToOneField(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="harness_subagent_config",
    )
    max_depth = models.PositiveIntegerField(default=DEFAULT_MAX_DEPTH)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "harness_subagent_config"
        ordering = ["-updated_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(max_depth__gte=1),
                name="harness_subagent_config_depth_gte_1",
            ),
        ]

    def __str__(self) -> str:
        """Return a short representation of the config."""
        return f"SubagentConfig(org={self.organization_id})"


class RecentModel(models.Model):
    """
    Per-user recently used composer model and agent selection, org-scoped.

    Written on successful chat sends (fire-and-forget); read to render the
    composer's Recent list (max. 6 in the UI). One row per (organization,
    user, model); ``effort`` is denormalized so the picker can restore the
    last-used effort per model without joining message history. The newest
    row also supplies the engine and mode for new chats.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization_id: uuid.UUID
    user_id: int
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="recent_models",
        help_text="Owning organization (scoping).",
    )
    user = models.ForeignKey(
        "accounts.User",
        on_delete=models.CASCADE,
        related_name="recent_models",
        help_text="User who used the model.",
    )
    model = models.CharField(
        max_length=255,
        help_text="Catalog model id (e.g. openrouter/provider/name).",
    )
    effort = models.CharField(
        max_length=50,
        default="",
        blank=True,
        help_text="Last-used reasoning effort for this model.",
    )
    harness_id = models.CharField(max_length=20, default="native")
    mode = models.CharField(max_length=10, default="build")
    last_used_at = models.DateTimeField(
        auto_now=True,
        db_index=True,
        help_text="When the model was last used (drives Recent ordering).",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "harness_recent_model"
        ordering = ["-last_used_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "user", "model"],
                name="harness_recent_model_org_user_model_uniq",
            ),
        ]

    def __str__(self) -> str:
        """Return a short representation of the recent-model row."""
        return f"RecentModel(org={self.organization_id}, {self.model})"
