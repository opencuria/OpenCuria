"""
Database models for the harness app: agent settings and the persistent
session, message and part store.

Feature models (provider accounts, questions, todos, engine runs, provider
turns, execution commands, scheduled messages) live in their feature packages
and are imported at the end of this module so Django registers them.

``PermissionRequest.session_id`` stays a plain UUID field: pointing it
at ``HarnessSession`` as an FK would create a hard model dependency
between the permissions subpackage and the session tables, and would
force every permission test to create a full workspace/session graph.
The plain UUID keeps permission lifecycle independent while still
identifying the owning harness session.
"""

from __future__ import annotations

import uuid

from django.db import models
from django.utils import timezone

from .constants import DEFAULT_MAX_DEPTH


class HarnessSessionStatus(models.TextChoices):
    """Lifecycle states of a harness session."""

    BUSY = "busy", "Busy"
    IDLE = "idle", "Idle"


class HarnessSessionMode(models.TextChoices):
    """Agent execution mode for a harness session."""

    PLAN = "plan", "Plan"
    BUILD = "build", "Build"


class AgentEffortStrategy(models.TextChoices):
    """How a subagent derives its reasoning effort."""

    FIXED = "fixed", "Fixed"
    INHERIT = "inherit", "Inherit"
    LOWEST = "lowest", "Lowest"
    MEDIUM = "medium", "Medium"
    HIGHEST = "highest", "Highest"


class AgentConfig(models.Model):
    """
    Per-agent model/effort config (one row per org+agent).
    """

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


class HarnessSession(models.Model):
    """One persistent agent conversation bound to a workspace.

    Child sessions (subagents) link to their parent via ``parent``.
    The owning workspace is referenced by string FK (``runners.Workspace``)
    so the harness app never imports the runners models at module level.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        "runners.Workspace",
        on_delete=models.CASCADE,
        related_name="harness_sessions",
        help_text="Workspace this session runs in.",
    )
    parent = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="children",
        help_text="Parent session for subagent runs (null for top-level).",
    )
    organization_id = models.UUIDField(
        help_text="Owning organization for scoping (mirrors workspace org).",
    )
    title = models.CharField(max_length=255, blank=True, default="")
    mode = models.CharField(
        max_length=16,
        choices=HarnessSessionMode.choices,
        default=HarnessSessionMode.BUILD,
    )
    agent_name = models.CharField(max_length=64, default="build")
    model = models.CharField(max_length=255, blank=True, default="")
    reasoning_effort = models.CharField(
        max_length=16,
        blank=True,
        default="",
        help_text="OpenRouter reasoning effort (low|medium|high|xhigh|max).",
    )
    status = models.CharField(
        max_length=16,
        choices=HarnessSessionStatus.choices,
        default=HarnessSessionStatus.IDLE,
    )
    cost = models.FloatField(default=0.0)
    tokens = models.JSONField(
        default=dict,
        blank=True,
        help_text="Aggregated token usage {prompt, completion, total}.",
    )
    skill_ids = models.JSONField(
        default=list,
        blank=True,
        help_text="Selected skill UUIDs persisted for subsequent runs.",
    )
    harness_id = models.CharField(
        max_length=16,
        default="native",
        help_text="Execution engine that owns this session.",
    )
    created_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="harness_sessions",
        help_text="User who owns this session and its engine authorization.",
    )
    external_session_id = models.CharField(max_length=64, blank=True, default="")
    engine_state = models.JSONField(
        default=dict,
        blank=True,
        help_text="Engine-specific resumable session state (no credentials).",
    )
    last_read_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the user last opened this session (null = never read).",
    )
    manual_unread_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the user explicitly marked this session unread.",
    )
    last_message_at = models.DateTimeField(
        default=timezone.now,
        db_index=True,
        help_text=(
            "Last completed user or assistant message (not tools, not last open)."
        ),
    )
    summary = models.CharField(
        max_length=200,
        blank=True,
        default="",
        help_text=(
            "One-sentence status and next step of the last finished run. "
            "Cleared when a new run starts."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "harness_session"
        ordering = ["created_at"]

    def __str__(self) -> str:
        """Return a short representation of the session."""
        return f"HarnessSession({str(self.id)[:8]}, {self.mode}, {self.status})"


class HarnessMessageRole(models.TextChoices):
    """Roles of persisted harness messages."""

    USER = "user", "User"
    ASSISTANT = "assistant", "Assistant"


class HarnessMessage(models.Model):
    """One user prompt or assistant answer inside a harness session.

    The assistant message acts as the shell for streamed parts:
    ``HarnessRunner`` events append deltas to its child ``HarnessPart``
    rows and accumulate cost/tokens here.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(
        HarnessSession,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    role = models.CharField(max_length=16, choices=HarnessMessageRole.choices)
    content = models.TextField(blank=True, default="")
    model = models.CharField(max_length=255, blank=True, default="")
    reasoning_effort = models.CharField(
        max_length=16,
        blank=True,
        default="",
        help_text="OpenRouter reasoning effort snapshotted for this turn.",
    )
    provider = models.CharField(max_length=64, blank=True, default="")
    cost = models.FloatField(default=0.0)
    tokens = models.JSONField(
        default=dict,
        blank=True,
        help_text="Usage for this message {prompt, completion, total}.",
    )
    finish = models.CharField(max_length=32, blank=True, default="")
    error = models.TextField(blank=True, default="")
    skill_ids = models.JSONField(
        default=list,
        blank=True,
        help_text="Skill UUIDs active for this user turn.",
    )
    harness_id = models.CharField(
        max_length=16,
        default="native",
        help_text="Execution engine that produced this message.",
    )
    engine_meta = models.JSONField(
        default=dict,
        blank=True,
        help_text="Secret-free engine-specific message metadata.",
    )
    notice_dismissed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the user dismissed the stopped/failed notice for this message.",
    )
    position = models.PositiveIntegerField(
        default=0,
        db_index=True,
        help_text="Per-session chronological order (0-based, gap-tolerant).",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "harness_message"
        ordering = ["position", "created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["session", "position"],
                name="harness_message_session_position_uniq",
            ),
        ]

    def __str__(self) -> str:
        """Return a short representation of the message."""
        return f"HarnessMessage({self.role}, session={str(self.session_id)[:8]})"


class HarnessPartType(models.TextChoices):
    """Block types of a persisted harness part."""

    TEXT = "text", "Text"
    REASONING = "reasoning", "Reasoning"
    TOOL = "tool", "Tool"
    STEP_START = "step-start", "Step start"
    STEP_FINISH = "step-finish", "Step finish"
    SUBTASK = "subtask", "Subtask"
    PATCH = "patch", "Patch"
    COMPACTION = "compaction", "Compaction"
    STEER = "steer", "Steer"


class HarnessPartState(models.TextChoices):
    """Lifecycle states of a persisted harness part."""

    PENDING = "pending", "Pending"
    RUNNING = "running", "Running"
    COMPLETED = "completed", "Completed"
    ERROR = "error", "Error"


class HarnessPart(models.Model):
    """One streamed block (text/tool/step/subtask) of an assistant message."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    message = models.ForeignKey(
        HarnessMessage,
        on_delete=models.CASCADE,
        related_name="parts",
    )
    type = models.CharField(max_length=16, choices=HarnessPartType.choices)
    state = models.CharField(
        max_length=16,
        choices=HarnessPartState.choices,
        default=HarnessPartState.PENDING,
    )
    call_id = models.CharField(max_length=255, blank=True, default="")
    input = models.JSONField(default=dict, blank=True)
    output = models.TextField(blank=True, default="")
    title = models.CharField(max_length=512, blank=True, default="")
    meta = models.JSONField(
        default=dict,
        blank=True,
        help_text="Extra payload (step number, cost, tokens, subtask id).",
    )
    display = models.JSONField(
        default=dict,
        blank=True,
        help_text=(
            "Bounded timeline display projection; full details stay in "
            "input/output/meta."
        ),
    )
    position = models.PositiveIntegerField(
        default=0,
        db_index=True,
        help_text="Per-message chronological order (0-based, gap-tolerant).",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "harness_part"
        ordering = ["position", "created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["message", "position"],
                name="harness_part_message_position_uniq",
            ),
        ]

    def __str__(self) -> str:
        """Return a short representation of the part."""
        return f"HarnessPart({self.type}, {self.state})"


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


# Sidecar models of feature packages, imported last so Django registers them.
from .engines.models import HarnessRun, HarnessTranscriptBatch  # noqa: E402,F401
from .execution.command_models import (  # noqa: E402,F401
    HarnessCommand,
    HarnessExecutionHeartbeat,
    HarnessSteeringSnapshot,
)
from .interactions.models import QuestionRequest  # noqa: E402,F401
from .permissions.models import (  # noqa: E402,F401
    PermissionAllowlist,
    PermissionRequest,
)
from .provider_accounts.models import (  # noqa: E402,F401
    ProviderConfig,
    ProviderConnection,
    ProviderOAuthFlow,
    ProviderRefreshLease,
    ProviderSelection,
)
from .provider_turns.models import ProviderTurn, ProviderTurnMutex  # noqa: E402,F401
from .scheduled_messages.models import HarnessScheduledMessage  # noqa: E402,F401
from .todos.models import Todo  # noqa: E402,F401
