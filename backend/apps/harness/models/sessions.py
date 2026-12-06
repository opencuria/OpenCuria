"""Persistent harness sessions with their message and part store.

``PermissionRequest.session_id`` stays a plain UUID field: pointing it
at ``HarnessSession`` as an FK would create a hard model dependency
between the permissions subpackage and the session tables, and would
force every permission test to create a full workspace/session graph.
The plain UUID keeps permission lifecycle independent while still
identifying the owning harness session.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any, Protocol

from django.db import models
from django.utils import timezone

from common.models import creation_timestamp, update_timestamp, uuid_primary_key

if TYPE_CHECKING:
    from datetime import datetime

    from django.db.models.fields.related_descriptors import RelatedManager

    from apps.accounts.models import User


class HarnessWorkspace(Protocol):
    """The columns of the owning ``runners.Workspace`` the harness reads.

    The harness never imports the runners models, so its sessions type the
    workspace relation by what they use.
    """

    @property
    def name(self) -> str:
        """Owner-private workspace name."""
        ...

    @property
    def created_by_id(self) -> int | None:
        """Id of the workspace owner."""
        ...


class HarnessSessionStatus(models.TextChoices):
    """Lifecycle states of a harness session."""

    BUSY = "busy", "Busy"
    IDLE = "idle", "Idle"


class HarnessSessionMode(models.TextChoices):
    """Agent execution mode for a harness session."""

    PLAN = "plan", "Plan"
    BUILD = "build", "Build"


class HarnessSession(models.Model):
    """One persistent agent conversation bound to a workspace.

    Child sessions (subagents) link to their parent via ``parent``.
    The owning workspace is referenced by string FK (``runners.Workspace``)
    so the harness app never imports the runners models at module level.
    """

    workspace_id: uuid.UUID
    parent_id: uuid.UUID | None
    created_by_id: int | None
    children: RelatedManager[HarnessSession]
    messages: RelatedManager[HarnessMessage]
    # Set only by the repository reads that annotate them.
    workspace_name: str
    latest_assistant_completed_at: datetime | None
    latest_assistant_finish: str | None
    latest_assistant_error: str | None
    id = uuid_primary_key()
    workspace: models.ForeignKey[HarnessWorkspace] = models.ForeignKey(
        "runners.Workspace",
        on_delete=models.CASCADE,
        related_name="harness_sessions",
        help_text="Workspace this session runs in.",
    )
    parent: models.ForeignKey[HarnessSession | None] = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="children",
        help_text="Parent session for subagent runs (null for top-level).",
    )
    organization_id: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField(
        help_text="Owning organization for scoping (mirrors workspace org).",
    )
    title: models.CharField[str, str] = models.CharField(
        max_length=255, blank=True, default=""
    )
    mode: models.CharField[str, str] = models.CharField(
        max_length=16,
        choices=HarnessSessionMode.choices,
        default=HarnessSessionMode.BUILD,
    )
    agent_name: models.CharField[str, str] = models.CharField(
        max_length=64, default="build"
    )
    model: models.CharField[str, str] = models.CharField(
        max_length=255, blank=True, default=""
    )
    reasoning_effort: models.CharField[str, str] = models.CharField(
        max_length=16,
        blank=True,
        default="",
        help_text="OpenRouter reasoning effort (low|medium|high|xhigh|max).",
    )
    status: models.CharField[str, str] = models.CharField(
        max_length=16,
        choices=HarnessSessionStatus.choices,
        default=HarnessSessionStatus.IDLE,
    )
    cost: models.FloatField[float, float] = models.FloatField(default=0.0)
    tokens: models.JSONField[dict[str, int], dict[str, int]] = models.JSONField(
        default=dict,
        blank=True,
        help_text="Aggregated token usage {prompt, completion, total}.",
    )
    skill_ids: models.JSONField[list[str], list[str]] = models.JSONField(
        default=list,
        blank=True,
        help_text="Selected skill UUIDs persisted for subsequent runs.",
    )
    harness_id: models.CharField[str, str] = models.CharField(
        max_length=16,
        default="native",
        help_text="Execution engine that owns this session.",
    )
    created_by: models.ForeignKey[User | None] = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="harness_sessions",
        help_text="User who owns this session and its engine authorization.",
    )
    external_session_id: models.CharField[str, str] = models.CharField(
        max_length=64, blank=True, default=""
    )
    engine_state: models.JSONField[dict[str, Any], dict[str, Any]] = models.JSONField(
        default=dict,
        blank=True,
        help_text="Engine-specific resumable session state (no credentials).",
    )
    last_read_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(
            null=True,
            blank=True,
            help_text="When the user last opened this session (null = never read).",
        )
    )
    manual_unread_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(
            null=True,
            blank=True,
            help_text="When the user explicitly marked this session unread.",
        )
    )
    last_message_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        default=timezone.now,
        db_index=True,
        help_text=(
            "Last completed user or assistant message (not tools, not last open)."
        ),
    )
    summary: models.CharField[str, str] = models.CharField(
        max_length=200,
        blank=True,
        default="",
        help_text=(
            "One-sentence status and next step of the last finished run. "
            "Cleared when a new run starts."
        ),
    )
    created_at = creation_timestamp()
    updated_at = update_timestamp()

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

    session_id: uuid.UUID
    parts: RelatedManager[HarnessPart]
    # Set only by the repository reads that annotate or prefetch them.
    history_content: str
    summary_content: str
    timeline_content: str
    summary_parts: list[HarnessPart]
    id = uuid_primary_key()
    session: models.ForeignKey[HarnessSession] = models.ForeignKey(
        HarnessSession,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    role: models.CharField[str, str] = models.CharField(
        max_length=16, choices=HarnessMessageRole.choices
    )
    content: models.TextField[str, str] = models.TextField(blank=True, default="")
    model: models.CharField[str, str] = models.CharField(
        max_length=255, blank=True, default=""
    )
    reasoning_effort: models.CharField[str, str] = models.CharField(
        max_length=16,
        blank=True,
        default="",
        help_text="OpenRouter reasoning effort snapshotted for this turn.",
    )
    provider: models.CharField[str, str] = models.CharField(
        max_length=64, blank=True, default=""
    )
    cost: models.FloatField[float, float] = models.FloatField(default=0.0)
    tokens: models.JSONField[dict[str, int], dict[str, int]] = models.JSONField(
        default=dict,
        blank=True,
        help_text="Usage for this message {prompt, completion, total}.",
    )
    finish: models.CharField[str, str] = models.CharField(
        max_length=32, blank=True, default=""
    )
    error: models.TextField[str, str] = models.TextField(blank=True, default="")
    skill_ids: models.JSONField[list[str], list[str]] = models.JSONField(
        default=list,
        blank=True,
        help_text="Skill UUIDs active for this user turn.",
    )
    harness_id: models.CharField[str, str] = models.CharField(
        max_length=16,
        default="native",
        help_text="Execution engine that produced this message.",
    )
    engine_meta: models.JSONField[dict[str, Any], dict[str, Any]] = models.JSONField(
        default=dict,
        blank=True,
        help_text="Secret-free engine-specific message metadata.",
    )
    notice_dismissed_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(
            null=True,
            blank=True,
            help_text="When the user dismissed the stopped/failed notice for this message.",
        )
    )
    position: models.PositiveIntegerField[int, int] = models.PositiveIntegerField(
        default=0,
        db_index=True,
        help_text="Per-session chronological order (0-based, gap-tolerant).",
    )
    created_at = creation_timestamp()
    completed_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )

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

    message_id: uuid.UUID
    # Set only by the repository reads that annotate them.
    message_position: int
    summary_text: str
    id = uuid_primary_key()
    message: models.ForeignKey[HarnessMessage] = models.ForeignKey(
        HarnessMessage,
        on_delete=models.CASCADE,
        related_name="parts",
    )
    type: models.CharField[str, str] = models.CharField(
        max_length=16, choices=HarnessPartType.choices
    )
    state: models.CharField[str, str] = models.CharField(
        max_length=16,
        choices=HarnessPartState.choices,
        default=HarnessPartState.PENDING,
    )
    call_id: models.CharField[str, str] = models.CharField(
        max_length=255, blank=True, default=""
    )
    input: models.JSONField[dict[str, Any], dict[str, Any]] = models.JSONField(
        default=dict, blank=True
    )
    output: models.TextField[str, str] = models.TextField(blank=True, default="")
    title: models.CharField[str, str] = models.CharField(
        max_length=512, blank=True, default=""
    )
    meta: models.JSONField[dict[str, Any], dict[str, Any]] = models.JSONField(
        default=dict,
        blank=True,
        help_text="Extra payload (step number, cost, tokens, subtask id).",
    )
    display: models.JSONField[dict[str, Any], dict[str, Any]] = models.JSONField(
        default=dict,
        blank=True,
        help_text=(
            "Bounded timeline display projection; full details stay in "
            "input/output/meta."
        ),
    )
    position: models.PositiveIntegerField[int, int] = models.PositiveIntegerField(
        default=0,
        db_index=True,
        help_text="Per-message chronological order (0-based, gap-tolerant).",
    )
    created_at = creation_timestamp()
    updated_at = update_timestamp()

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
