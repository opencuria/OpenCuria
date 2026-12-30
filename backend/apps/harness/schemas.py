"""Request and response schemas of the harness adapters (mappers: presenters)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Literal

from ninja import Schema
from pydantic import ConfigDict, Field

from .constants import DEFAULT_MAX_DEPTH, MAX_SUBAGENT_DEPTH
from .engines.schemas import HarnessId
from .models.agent_settings import AgentEffortStrategy
from .models.sessions import HarnessSessionMode, HarnessSessionStatus
from .sessions.conversations import AttentionKind
from .todos.models import TodoStatus

if TYPE_CHECKING:
    pass

# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


#: Most messages one timeline request may return.
TIMELINE_MAX_LIMIT = 500


#: The client's own id of a message. It sends the message again with the same id when
#: no answer came (network errors, 502, 503, 504); the message still counts once.
ClientMessageId = Annotated[
    uuid.UUID | None,
    Field(
        description=(
            "The client's own id of the message, unique in the chat. A repeat with "
            "the same id gets the answer of the first request and sends nothing twice."
        )
    ),
]

#: Which messages of a client the server's copy stands for: usually one, several when
#: messages that came too late for a turn went on together.
ClientMessageIds = Annotated[
    list[str],
    Field(
        description=(
            "Ids under which the messages this one stands for were sent: each the "
            "client's own, or for one without that of its queue entry."
        )
    ),
]


class HarnessSessionCreateIn(Schema):
    """Request schema for starting a harness session."""

    prompt: str
    agent_name: str = "build"
    harness_id: str = "native"
    connection_id: uuid.UUID | None = None
    mode: str = "build"
    model: str = ""
    reasoning_effort: str = ""
    skill_ids: list[str] = []
    client_message_id: ClientMessageId = None


class HarnessSessionPatchIn(Schema):
    """Request schema for updating a harness session."""

    title: str = ""


class HarnessConversationOut(Schema):
    """Response schema for org-wide harness conversations."""

    session_id: uuid.UUID
    workspace_id: uuid.UUID
    workspace_name: str
    title: str
    status: HarnessSessionStatus
    mode: HarnessSessionMode
    agent_name: str
    harness_id: HarnessId = "native"
    model: str = ""
    reasoning_effort: str = ""
    unread: bool = False
    manual_unread: bool = False
    needs_attention: bool = False
    attention_kind: AttentionKind = ""
    updated_at: datetime
    last_message_at: datetime


class HarnessMessageIn(Schema):
    """Request schema for a follow-up prompt on a session."""

    prompt: str
    mode: str = ""
    model: str = ""
    reasoning_effort: str = ""
    skill_ids: list[str] = []
    client_message_id: ClientMessageId = None


class HarnessSteerIn(Schema):
    """Request schema for a message sent into a running turn."""

    prompt: str
    skill_ids: list[str] = []
    client_message_id: ClientMessageId = None


class HarnessSteerOut(Schema):
    """A queued (or withdrawn) message addressed to a running turn."""

    id: uuid.UUID
    content: str
    skill_ids: list[str] = []
    client_message_ids: ClientMessageIds = []
    created_at: datetime


class HarnessScheduledMessageIn(Schema):
    """Request schema for a message sent into the conversation later.

    Run options apply when the message starts a new turn; a message arriving
    while the agent works steers the running turn instead.
    """

    prompt: str
    send_at: datetime
    mode: str = ""
    model: str = ""
    reasoning_effort: str = ""
    skill_ids: list[str] = []
    client_message_id: ClientMessageId = None


class HarnessScheduledMessagePatchIn(Schema):
    """Request schema for moving a scheduled message to another time."""

    send_at: datetime


class HarnessScheduledMessageOut(Schema):
    """A message waiting to be sent into its conversation."""

    id: uuid.UUID
    session_id: uuid.UUID
    content: str
    send_at: datetime
    status: Literal["pending", "sending", "failed"]
    error: str = ""
    skill_ids: list[str] = []
    client_message_ids: ClientMessageIds = []
    created_at: datetime


class HarnessForkIn(Schema):
    """Copy a session through an answer, or all messages when omitted."""

    message_id: uuid.UUID | None = None


class HarnessMessageEditIn(Schema):
    """Request schema for editing a user message and rerunning.

    Without ``skill_ids`` the message keeps the skills it was sent with.
    """

    prompt: str
    mode: str = ""
    model: str = ""
    reasoning_effort: str = ""
    skill_ids: list[str] = []
    client_message_id: ClientMessageId = None


class HarnessModeIn(Schema):
    """Request schema for switching a session's plan|build mode."""

    mode: str


class HarnessPermissionResolveIn(Schema):
    """Request schema for resolving a permission request."""

    response: str


class HarnessQuestionResolveIn(Schema):
    """Request schema for answering a harness question request."""

    #: One answer per question; a multi-select answer is a list of labels.
    answers: list[str | list[str]] = []
    reject: bool = False


class HarnessQuestionOut(Schema):
    """Response schema for a resolved question request."""

    request_id: uuid.UUID
    status: str
    resumed: bool = True


class HarnessSessionOut(Schema):
    """Response schema for a harness session."""

    id: uuid.UUID
    workspace_id: uuid.UUID
    parent_id: uuid.UUID | None = None
    title: str
    summary: str = ""
    mode: HarnessSessionMode
    agent_name: str
    harness_id: HarnessId = "native"
    model: str
    reasoning_effort: str = ""
    status: HarnessSessionStatus
    cost: float
    tokens: dict[str, int] = {}
    #: Always empty: skills belong to messages. Released mobile apps copy it.
    skill_ids: list[str] = []
    unread: bool = False
    manual_unread: bool = False
    needs_attention: bool = False
    attention_kind: AttentionKind = ""
    created_at: datetime
    updated_at: datetime


class HarnessMessageOut(Schema):
    """Response schema for a harness message."""

    id: uuid.UUID
    harness_id: str = "native"
    role: str
    content: str
    model: str
    reasoning_effort: str = ""
    cost: float
    tokens: dict[str, object] = {}
    finish: str
    error: str
    #: When the provider account whose limit ended the turn is available again.
    retry_at: datetime | None = None
    skill_ids: list[str] = []
    client_message_ids: ClientMessageIds = []
    notice_dismissed_at: datetime | None = None
    position: int = 0
    message_position: int = 0
    created_at: datetime
    completed_at: datetime | None = None


class HarnessPartOut(Schema):
    """Response schema for a harness part."""

    id: uuid.UUID
    message_id: uuid.UUID
    type: str
    state: str
    call_id: str
    title: str
    output: str
    input: dict[str, object] = {}
    meta: dict[str, object] = {}
    position: int = 0
    message_position: int = 0


class HarnessTodoOut(Schema):
    """Response schema for a harness todo."""

    id: uuid.UUID
    content: str
    status: TodoStatus
    priority: str
    order: int


class HarnessPermissionOut(Schema):
    """Response schema for a resolved permission request."""

    request_id: uuid.UUID
    decision: str
    remember: str


class _ProviderConfigFields(Schema):
    """Org-wide helper-model defaults; agent defaults live in AgentConfig."""

    small_model: str = ""
    small_effort: str = ""


class ProviderConfigIn(_ProviderConfigFields):
    """Org-wide helper-model defaults; agent defaults live in AgentConfig."""

    speech_model: str | None = Field(default=None, max_length=255)
    voice_cleanup_model: str | None = Field(default=None, max_length=255)


class ProviderConfigOut(_ProviderConfigFields):
    """Saved org-wide helper-model defaults."""

    speech_model: str = ""
    voice_cleanup_model: str = ""


class AgentConfigIn(Schema):
    """Request schema for one agent config row."""

    agent: str
    model: str = ""
    effort: str = ""
    inherit_model: bool = False
    effort_strategy: str = "fixed"


class AgentConfigSaveIn(Schema):
    """Bulk save payload for agent configs."""

    configs: list[AgentConfigIn] = []


class AgentConfigOut(Schema):
    """Response schema for one agent config row."""

    agent: str
    mode: Literal["primary", "subagent"]
    description: str
    model: str = ""
    effort: str = ""
    inherit_model: bool = False
    effort_strategy: AgentEffortStrategy = AgentEffortStrategy.FIXED


class RecentModelOut(Schema):
    """One recently used composer model with its effort and agent selection."""

    model: str
    effort: str = ""
    harness_id: HarnessId = "native"
    mode: Literal["build", "plan"] = "build"
    last_used_at: datetime


class RecentModelSaveIn(Schema):
    """Record one model usage (called on successful send)."""

    model: str
    effort: str = ""
    harness_id: HarnessId = "native"
    mode: Literal["build", "plan"] = "build"


class SubagentConfigIn(Schema):
    """Request schema for org-wide subagent depth."""

    max_depth: int = Field(
        default=DEFAULT_MAX_DEPTH, strict=True, ge=1, le=MAX_SUBAGENT_DEPTH
    )


class SubagentConfigOut(Schema):
    """Response schema for org-wide subagent depth."""

    max_depth: int = DEFAULT_MAX_DEPTH


class ComputerUseConfigIn(Schema):
    """Partial update of desktop runtime settings."""

    model_config = ConfigDict(extra="forbid")

    max_steps: int = Field(default=15, ge=1, le=1000, strict=True)
    enable_recording: bool = Field(default=False, strict=True)
    screenshot_max_dimension: int = Field(default=2400, ge=320, le=7680, strict=True)


class ComputerUseConfigOut(ComputerUseConfigIn):
    """Effective desktop runtime settings."""


class ProviderAccountOut(Schema):
    """Safe metadata for one provider account."""

    id: str
    provider: Literal[
        "openrouter", "chatgpt", "amazon-bedrock", "openai-compatible", "claude-agent"
    ]
    label: str
    scope: Literal["personal", "organization"]
    connected: bool
    is_active: bool
    can_manage: bool
    base_url: str = ""
    api_key_hint: str = ""
    account_id: str = ""
    region: str = ""
    auth_method: str = ""
    models: list[str] = []
    auth_type: str = ""


class ProviderAccountIn(Schema):
    """Create/update payload for a named provider account."""

    label: str = ""
    shared: bool = False
    api_key: str = ""
    base_url: str = ""
    models: list[str] = []
    auth_method: str = ""
    region: str = "us-east-1"
    access_key_id: str = ""
    secret_access_key: str = ""
    session_token: str = ""
    bearer_token: str = ""
    token: str = ""
    auth_type: str = "api_token"


class ProviderSelectionIn(Schema):
    """Explicit active-account choice, including an empty selection."""

    account_id: uuid.UUID | None = Field(...)


class ChatGPTOAuthStartIn(Schema):
    """Optional account identity for a new or reconnecting ChatGPT flow."""

    label: str = ""
    shared: bool | None = None
    account_id: uuid.UUID | None = None


class ChatGPTOAuthCancelIn(Schema):
    """Exact pending OAuth flow identifier for cancellation."""

    flow_id: uuid.UUID


class ChatGPTOAuthStartOut(Schema):
    """Response for starting the ChatGPT device OAuth flow."""

    flow_id: str
    user_code: str
    verification_url: str
    interval: int
    expires_in: int


class ChatGPTOAuthStatusOut(Schema):
    """Response for polling ChatGPT device OAuth status."""

    status: Literal["pending", "connected", "expired", "denied", "cancelled"]
    account_id: str = ""


class TimelineWindowIn(Schema):
    """Optional bounds on the messages a timeline returns (message positions)."""

    limit: int | None = Field(None, ge=1, le=TIMELINE_MAX_LIMIT)
    before: int | None = Field(None, ge=0)
    since: int | None = Field(None, ge=0)


# ---------------------------------------------------------------------------
# Test logins and the desktop login menu
# ---------------------------------------------------------------------------


class TestLoginOut(Schema):
    """A test account of the user's app: test data the user sees and copies."""

    __test__ = False  # Not a pytest test class.

    name: str
    #: Local origin (``http://localhost:<port>``) the login belongs to.
    origin: str
    username: str
    password: str
    note: str = ""


class TestLoginFileOut(Schema):
    """One repository's ``.opencuria/test-logins.json``."""

    __test__ = False  # Not a pytest test class.

    #: Absolute path of the file in the workspace.
    path: str
    logins: list[TestLoginOut]
    #: Entries that were skipped, and why (never their values).
    errors: list[str]


class TestLoginsOut(Schema):
    """Test-login files of a workspace, or those for one local origin."""

    __test__ = False  # Not a pytest test class.

    #: The local origin the logins were picked for; None: every login.
    origin: str | None = None
    files: list[TestLoginFileOut]


class DesktopWebsiteLoginOut(Schema):
    """A website login the desktop menu fills; its password is never shown."""

    id: uuid.UUID
    name: str
    username: str


class DesktopLoginsOut(Schema):
    """The logins that fit the active tab of the shared workspace browser."""

    #: Origin of the active tab; None while the browser has no tab.
    origin: str | None
    #: Test-login files of the tab's local app, with its origin's logins.
    test_logins: list[TestLoginFileOut]
    website_logins: list[DesktopWebsiteLoginOut]


class DesktopLoginFillIn(Schema):
    """A login to fill into the active tab: one test or one website login."""

    viewer_client_id: uuid.UUID
    #: The tab origin the menu showed; a tab that changed since is not filled.
    origin: str = Field(max_length=2048)
    #: Name of a test login of the tab's origin.
    test_login: str = Field(default="", max_length=1024)
    #: A website login attached to the workspace.
    credential_id: uuid.UUID | None = None


DesktopLoginFillStatus = Literal[
    "filled",
    "origin_not_allowed",
    "no_login_form",
    "origin_changed",
    "login_not_found",
    "browser_unavailable",
    "failed",
]


class DesktopLoginFillOut(Schema):
    """What filling did; never a value."""

    status: DesktopLoginFillStatus
    origin: str
    #: Kinds of the filled fields (``username``, ``password``, ``totp``).
    filled: list[str]
