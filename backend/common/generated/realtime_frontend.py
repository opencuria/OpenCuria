# Generated from contracts/realtime/frontend.schema.json by
# scripts/contracts/realtime.py. Do not edit: change the schema and
# run `python scripts/contracts/realtime.py`.

from __future__ import annotations

from collections.abc import Awaitable
from typing import Any, Final, Generic, Literal, NotRequired, Protocol, TypeAlias, TypeVar

from typing_extensions import Self, TypedDict

class DesktopControl(TypedDict):
    """
    A user took the desktop input or gave it back; agents wait while a user controls it.
    """

    workspace_id: str
    user_control: bool


JsonValue: TypeAlias = Any
"""
Any JSON value.
"""


class DesktopStarted(TypedDict):
    """
    The desktop of a workspace runs; summaries never convey a client's own lease.
    """

    workspace_id: str
    task_id: NotRequired[str]
    proxy_url: str
    computer_use_active: bool
    viewer_held: bool
    mcp_active: bool
    holder_count: int
    generation: NotRequired[int]
    epoch: NotRequired[str]


class DesktopStopped(TypedDict):
    """
    The desktop of a workspace stopped.
    """

    workspace_id: str
    task_id: str | None
    """
    Null when the desktop stopped without a viewer task.
    """
    generation: NotRequired[int]
    epoch: NotRequired[str]


class DesktopSummary(TypedDict):
    """
    Aggregate desktop state clients may see (never an individual lease identity); part of desktop:started and desktop:viewer_released.
    """

    viewer_held: bool
    mcp_active: bool
    holder_count: int
    generation: NotRequired[int]
    epoch: NotRequired[str]


class DesktopViewerReleased(TypedDict):
    """
    The viewer lease ended while computer use keeps the desktop.
    """

    workspace_id: str
    task_id: str
    computer_use_active: bool
    viewer_held: bool
    mcp_active: bool
    holder_count: int
    generation: NotRequired[int]
    epoch: NotRequired[str]


class FileEntry(TypedDict):
    """
    One directory entry.
    """

    name: str
    path: str
    type: Literal['file', 'directory']
    size: int


class FilesFind(TypedDict):
    """
    Search workspace file names; answered by files:find_result.
    """

    workspace_id: str
    request_id: str
    query: str
    limit: NotRequired[int]


class FilesList(TypedDict):
    """
    List a workspace directory; answered by files:list_result.
    """

    workspace_id: str
    request_id: str
    path: NotRequired[str]


class FilesListResult(TypedDict):
    """
    Directory listing; error and code are set when the request failed.
    """

    workspace_id: str
    request_id: str
    path: str
    entries: list[FileEntry]
    error: NotRequired[str]
    code: NotRequired[str]


class FoundFile(TypedDict):
    """
    A file search hit: workspace-absolute path and file name.
    """

    path: str
    name: str


class HarnessConversationsChanged(TypedDict):
    """
    The conversation list of a workspace changed.
    """

    workspace_id: str


class HarnessDiffPreviewLine(TypedDict):
    """
    One line of a bounded diff preview.
    """

    type: Literal['add', 'del', 'context']
    oldNo: int | None
    newNo: int | None
    content: str


HarnessPartState: TypeAlias = Literal['pending', 'running', 'completed', 'error']


class HarnessPermissionDecided(TypedDict):
    """
    A tool permission gate was decided.
    """

    workspace_id: str
    session_id: str
    root_session_id: str
    request_id: str
    decision: str
    remember: str


class HarnessPermissionRequested(TypedDict):
    """
    A tool permission gate is waiting for the user.
    """

    workspace_id: str
    session_id: str
    root_session_id: str
    request_id: str
    tool: str
    pattern: str
    title: str
    call_id: str
    agent_name: str


HarnessPermissionRequired: TypeAlias = (
    HarnessPermissionRequested | HarnessPermissionDecided
)
"""
harness.permission_required: a gate opened or was decided.
"""


class HarnessQuestionOption(TypedDict):
    """
    One answer option.
    """

    label: str
    description: NotRequired[str]


class HarnessQuestionPreviewRow(TypedDict):
    """
    A question with its answer in a part display.
    """

    header: NotRequired[str]
    question: str
    answer: NotRequired[str]
    options: NotRequired[list[HarnessQuestionOption]]
    multiple: NotRequired[bool]


class HarnessQuestionSettled(TypedDict):
    """
    A question gate was answered, rejected or timed out.
    """

    workspace_id: str
    session_id: str
    root_session_id: str
    request_id: str
    status: Literal['answered', 'rejected', 'timed_out']


class HarnessScheduledMessage(TypedDict):
    """
    A message the server sends into its chat at send_at.
    """

    id: str
    session_id: str
    content: str
    send_at: str
    status: Literal['pending', 'sending', 'failed']
    error: str
    skill_ids: list[str]
    client_message_ids: list[str]
    """
    The clients' own ids of the messages this one stands for.
    """
    created_at: str


class HarnessScheduledMessages(TypedDict):
    """
    Full snapshot of the scheduled messages of a session.
    """

    workspace_id: str
    session_id: str
    messages: list[HarnessScheduledMessage]


class HarnessSessionStatus(TypedDict):
    """
    A session became busy or idle.
    """

    workspace_id: str
    session_id: str
    status: Literal['busy', 'idle']
    message_id: NotRequired[str]
    user_message_id: NotRequired[str]
    model: str
    reasoning_effort: str


class HarnessSessionSummary(TypedDict):
    """
    New recap of a conversation.
    """

    workspace_id: str
    session_id: str
    summary: str


class HarnessSteer(TypedDict):
    """
    A queued steering message.
    """

    id: str
    content: str
    skill_ids: list[str]
    client_message_ids: list[str]
    """
    The clients' own ids of the messages this one stands for.
    """
    created_at: str


class HarnessSteerQueue(TypedDict):
    """
    Full snapshot of the queued steers of a session.
    """

    workspace_id: str
    session_id: str
    steers: list[HarnessSteer]


class HarnessSubtaskFinished(TypedDict):
    """
    A subagent finished.
    """

    workspace_id: str
    session_id: str
    message_id: str
    subtask_id: str
    agent: NotRequired[str]
    status: str
    summary: str
    child_session_id: NotRequired[str]


class HarnessSubtaskStarted(TypedDict):
    """
    A subagent started.
    """

    workspace_id: str
    session_id: str
    message_id: str
    subtask_id: str
    agent: str
    description: str
    part_id: str
    part_position: NotRequired[int]
    child_session_id: NotRequired[str]
    model: NotRequired[str]
    reasoning_effort: NotRequired[str]


class HarnessTodo(TypedDict):
    """
    One todo entry.
    """

    id: str
    content: str
    status: Literal['pending', 'in_progress', 'completed', 'cancelled']
    priority: str
    order: int


class HarnessTodoUpdated(TypedDict):
    """
    Full todo list of a session.
    """

    workspace_id: str
    session_id: str
    message_id: str
    todos: list[HarnessTodo]
    step: NotRequired[int]


class ProcessRemoved(TypedDict):
    """
    A background process was removed.
    """

    workspace_id: str
    process_id: str


ProcessStatus: TypeAlias = Literal['running', 'exited', 'killed', 'failed']
"""
Lifecycle status of a workspace background process (REST ProcessStatus).
"""


class RunnerConnectivity(TypedDict):
    """
    The runner of a workspace went online or offline.
    """

    workspace_id: str
    runner_id: str


class RunnerUpdateChanged(TypedDict):
    """
    The version, update or setting of a runner the user manages changed; read the runner again.
    """

    runner_id: str


class ServerRestarting(TypedDict):
    """
    The API server is about to end this connection. Connect again at once; another one answers.
    """


class TerminalAttach(TypedDict):
    """
    Go on with a terminal of the user, on a new connection or after a gap in its output. Answered by terminal:attached, terminal:closed (reason unknown: it is gone or not the user's) or terminal:error (not possible at the moment: try again).
    """

    workspace_id: str
    terminal_id: str
    position: NotRequired[int | None]
    """
    Next output byte the client needs; null: everything still kept.
    """


class TerminalAttached(TypedDict):
    """
    The connection receives the terminal's output from now on.
    """

    workspace_id: str
    terminal_id: str
    position: int
    """
    Offset of the next output byte. Higher than the requested one when the output in between is lost.
    """


class TerminalClose(TypedDict):
    """
    Close a terminal of the user.
    """

    workspace_id: str
    terminal_id: str


class TerminalClosed(TypedDict):
    """
    A terminal ended: idle, evicted, detached, closed or exited; unknown: it is gone or not the user's.
    """

    workspace_id: str
    terminal_id: str
    reason: NotRequired[str]


class TerminalError(TypedDict):
    """
    A terminal command was refused for now (the workspace is busy or its runner away).
    """

    workspace_id: NotRequired[str]
    terminal_id: NotRequired[str]
    error: str
    code: str


class TerminalInput(TypedDict):
    """
    Keyboard input for a terminal.
    """

    workspace_id: str
    terminal_id: str
    data: str
    """
    Base64 encoded bytes.
    """


class TerminalOutput(TypedDict):
    """
    Terminal output.
    """

    workspace_id: str
    terminal_id: str
    data: str
    """
    Base64 encoded bytes.
    """
    position: NotRequired[int]
    """
    Offset of the first byte of data in the terminal's output; missing for runners before 1.0. Output may arrive again: skip what is known already, and attach again when bytes before it are missing.
    """


class TerminalResize(TypedDict):
    """
    Resize a terminal.
    """

    workspace_id: str
    terminal_id: str
    cols: NotRequired[int]
    rows: NotRequired[int]


class TerminalStarted(TypedDict):
    """
    A terminal of the user started. The connection that asked for it receives its output; any other one attaches first.
    """

    workspace_id: str
    terminal_id: str
    task_id: str
    position: NotRequired[int]
    """
    Offset of the next output byte; missing for runners before 1.0.
    """


class WorkspaceDiskUsage(TypedDict):
    """
    Guest filesystem usage of a workspace.
    """

    used_bytes: int
    free_bytes: int
    total_bytes: int
    observed_at: str
    """
    ISO 8601 time of the sample.
    """


class WorkspaceDiskUsageChanged(TypedDict):
    """
    New guest disk usage of a workspace.
    """

    workspace_id: str
    disk_usage: WorkspaceDiskUsage


class WorkspaceError(TypedDict):
    """
    A workspace task failed; task_id is absent for recovery diagnostics.
    """

    workspace_id: str
    task_id: NotRequired[str]
    error: str


class WorkspaceSubscription(TypedDict):
    """
    Join or leave the event room of a workspace.
    """

    workspace_id: str


WorkspaceStatus: TypeAlias = Literal[
    'creating',
    'running',
    'stopped',
    'failed',
    'pending_deletion',
    'deleting',
    'deleted',
    'delete_failed',
]
"""
Control-plane lifecycle status of a workspace (REST WorkspaceStatus).
"""


WorkspaceSharing: TypeAlias = Literal['private', 'previews', 'use', 'manage']
"""
How far the owner shares a workspace with its organization's members (REST WorkspaceSharing).
"""


WorkspaceOperation: TypeAlias = Literal[
    'creating',
    'starting',
    'stopping',
    'restarting',
    'removing',
    'capturing_image',
    'resetting',
    'updating',
    'synchronizing_credentials',
]
"""
Blocking lifecycle operation running against a workspace (REST WorkspaceOperation).
"""


class FilesFindResult(TypedDict):
    """
    File search result; error and code are set when the request failed.
    """

    workspace_id: str
    request_id: str
    query: str
    paths: list[FoundFile]
    truncated: bool
    error: NotRequired[str]
    code: NotRequired[str]


class HarnessPartDisplay(TypedDict, extra_items=JsonValue):
    """
    Bounded, safe display projection of a part.
    """

    tool: NotRequired[str]
    summary: NotRequired[str]
    path: NotRequired[str]
    preview: NotRequired[list[HarnessDiffPreviewLine]]
    additions: NotRequired[int]
    deletions: NotRequired[int]
    question_rows: NotRequired[list[HarnessQuestionPreviewRow]]
    subtask_id: NotRequired[str]
    child_session_id: NotRequired[str]
    agent: NotRequired[str]
    status: NotRequired[str]
    step: NotRequired[int]
    auto: NotRequired[bool]
    overflow: NotRequired[bool]
    skill_ids: NotRequired[list[str]]
    client_message_ids: NotRequired[list[str]]
    """
    The clients' own ids of the messages this one stands for.
    """


class HarnessQuestionItem(TypedDict):
    """
    One question of a question gate.
    """

    header: NotRequired[str]
    question: str
    options: NotRequired[list[HarnessQuestionOption]]
    multiple: NotRequired[bool]


class ProcessStatusChanged(TypedDict):
    """
    A background process changed its status.
    """

    workspace_id: str
    process_id: str
    status: ProcessStatus
    exit_code: int | None
    pid: int | None
    log_path: NotRequired[str]
    run_count: NotRequired[int]


class WorkspaceOperationChanged(TypedDict):
    """
    The running lifecycle operation of a workspace changed.
    """

    workspace_id: str
    active_operation: WorkspaceOperation | None
    intervention_required: NotRequired[bool]
    lifecycle_diagnostic: NotRequired[str]


class WorkspaceStatusChanged(TypedDict):
    """
    A workspace changed its lifecycle status.
    """

    workspace_id: str
    status: WorkspaceStatus
    credentials_present: NotRequired[bool]
    task_id: NotRequired[str]


class WorkspaceSharingChanged(TypedDict):
    """
    The owner changed how far a workspace is shared; clients reload it and their access to it.
    """

    workspace_id: str
    sharing: WorkspaceSharing


class HarnessPartDelta(TypedDict):
    """
    What changed in a part (one key per emit, plus title/call_id/state/display).
    """

    text: NotRequired[str]
    reasoning: NotRequired[str]
    step_start: NotRequired[int]
    step_finish: NotRequired[int]
    cost: NotRequired[float]
    tokens: NotRequired[dict[str, float]]
    context: NotRequired[dict[str, float]]
    tool_started: NotRequired[str]
    tool_completed: NotRequired[str]
    tool_error: NotRequired[str]
    title: NotRequired[str]
    call_id: NotRequired[str]
    patch: NotRequired[str]
    compaction: NotRequired[bool]
    steer: NotRequired[str]
    steer_id: NotRequired[str]
    skill_ids: NotRequired[list[str]]
    client_message_ids: NotRequired[list[str]]
    """
    The clients' own ids of the messages this one stands for.
    """
    state: NotRequired[HarnessPartState]
    display: NotRequired[HarnessPartDisplay]
    retry_scheduled: NotRequired[int | None]
    retry_attempt: NotRequired[int | None]


class HarnessPartUpdated(TypedDict):
    """
    A streamed change of the current assistant message.
    """

    workspace_id: str
    session_id: str
    message_id: str
    """
    Assistant message of the turn (routing key).
    """
    delta: HarnessPartDelta
    step: NotRequired[int]
    part_id: NotRequired[str | None]
    part_position: NotRequired[int]
    text_offset: NotRequired[int]
    """
    Where the delta's text or reasoning starts in the part's output, in UTF-16 code units.
    """


class HarnessQuestionAsked(TypedDict):
    """
    A question gate is waiting for the user.
    """

    workspace_id: str
    session_id: str
    root_session_id: str
    request_id: str
    questions: list[HarnessQuestionItem]
    call_id: str
    status: Literal['pending']
    agent_name: str


HarnessQuestionRequired: TypeAlias = HarnessQuestionAsked | HarnessQuestionSettled
"""
harness.question_required: a gate opened or settled.
"""


# ---------------------------------------------------------------------------
# Event catalogue and constants (scripts/contracts/realtime.py)
# ---------------------------------------------------------------------------

P = TypeVar("P")
A = TypeVar("A")


class ServerEvent(str, Generic[P]):
    """An event the backend emits to /frontend clients.

    The value is the event name; ``payload`` is the payload type.
    """

    payload: Any

    def __new__(cls, name: str, payload: Any) -> Self:
        """Name an event and attach its payload type."""
        event = super().__new__(cls, name)
        event.payload = payload
        return event


class ServerEventEmitter(Protocol):
    """Sends a ``ServerEvent`` with its payload, for example ``sio.emit``."""

    def __call__(self, event: ServerEvent[P], payload: P, /) -> Awaitable[None]:
        """Send *payload* as *event*."""
        ...


SERVER_RESTARTING: Final = ServerEvent[ServerRestarting]("server:restarting", ServerRestarting)
WORKSPACE_STATUS_CHANGED: Final = ServerEvent[WorkspaceStatusChanged]("workspace:status_changed", WorkspaceStatusChanged)
WORKSPACE_SHARING_CHANGED: Final = ServerEvent[WorkspaceSharingChanged]("workspace:sharing_changed", WorkspaceSharingChanged)
WORKSPACE_OPERATION_CHANGED: Final = ServerEvent[WorkspaceOperationChanged]("workspace:operation_changed", WorkspaceOperationChanged)
WORKSPACE_DISK_USAGE_CHANGED: Final = ServerEvent[WorkspaceDiskUsageChanged]("workspace:disk_usage_changed", WorkspaceDiskUsageChanged)
WORKSPACE_ERROR: Final = ServerEvent[WorkspaceError]("workspace:error", WorkspaceError)
RUNNER_ONLINE: Final = ServerEvent[RunnerConnectivity]("runner:online", RunnerConnectivity)
RUNNER_OFFLINE: Final = ServerEvent[RunnerConnectivity]("runner:offline", RunnerConnectivity)
RUNNER_UPDATE_CHANGED: Final = ServerEvent[RunnerUpdateChanged]("runner:update_changed", RunnerUpdateChanged)
PROCESS_STATUS_CHANGED: Final = ServerEvent[ProcessStatusChanged]("process:status_changed", ProcessStatusChanged)
PROCESS_REMOVED: Final = ServerEvent[ProcessRemoved]("process:removed", ProcessRemoved)
TERMINAL_STARTED: Final = ServerEvent[TerminalStarted]("terminal:started", TerminalStarted)
TERMINAL_ATTACHED: Final = ServerEvent[TerminalAttached]("terminal:attached", TerminalAttached)
TERMINAL_OUTPUT: Final = ServerEvent[TerminalOutput]("terminal:output", TerminalOutput)
TERMINAL_CLOSED: Final = ServerEvent[TerminalClosed]("terminal:closed", TerminalClosed)
TERMINAL_ERROR: Final = ServerEvent[TerminalError]("terminal:error", TerminalError)
DESKTOP_STARTED: Final = ServerEvent[DesktopStarted]("desktop:started", DesktopStarted)
DESKTOP_STOPPED: Final = ServerEvent[DesktopStopped]("desktop:stopped", DesktopStopped)
DESKTOP_VIEWER_RELEASED: Final = ServerEvent[DesktopViewerReleased]("desktop:viewer_released", DesktopViewerReleased)
DESKTOP_CONTROL: Final = ServerEvent[DesktopControl]("desktop:control", DesktopControl)
FILES_LIST_RESULT: Final = ServerEvent[FilesListResult]("files:list_result", FilesListResult)
FILES_FIND_RESULT: Final = ServerEvent[FilesFindResult]("files:find_result", FilesFindResult)
HARNESS_PART_UPDATED: Final = ServerEvent[HarnessPartUpdated]("harness.part_updated", HarnessPartUpdated)
HARNESS_PERMISSION_REQUIRED: Final = ServerEvent[HarnessPermissionRequired]("harness.permission_required", HarnessPermissionRequired)
HARNESS_QUESTION_REQUIRED: Final = ServerEvent[HarnessQuestionRequired]("harness.question_required", HarnessQuestionRequired)
HARNESS_SESSION_STATUS: Final = ServerEvent[HarnessSessionStatus]("harness.session_status", HarnessSessionStatus)
HARNESS_SESSION_SUMMARY: Final = ServerEvent[HarnessSessionSummary]("harness.session_summary", HarnessSessionSummary)
HARNESS_CONVERSATIONS_CHANGED: Final = ServerEvent[HarnessConversationsChanged]("harness.conversations_changed", HarnessConversationsChanged)
HARNESS_STEER_QUEUE: Final = ServerEvent[HarnessSteerQueue]("harness.steer_queue", HarnessSteerQueue)
HARNESS_SCHEDULED_MESSAGES: Final = ServerEvent[HarnessScheduledMessages]("harness.scheduled_messages", HarnessScheduledMessages)
HARNESS_TODO_UPDATED: Final = ServerEvent[HarnessTodoUpdated]("harness.todo_updated", HarnessTodoUpdated)
HARNESS_SUBTASK_STARTED: Final = ServerEvent[HarnessSubtaskStarted]("harness.subtask_started", HarnessSubtaskStarted)
HARNESS_SUBTASK_FINISHED: Final = ServerEvent[HarnessSubtaskFinished]("harness.subtask_finished", HarnessSubtaskFinished)

#: Events the backend emits to clients of the /frontend namespace.
SERVER_EVENTS: Final = (
    SERVER_RESTARTING,
    WORKSPACE_STATUS_CHANGED,
    WORKSPACE_SHARING_CHANGED,
    WORKSPACE_OPERATION_CHANGED,
    WORKSPACE_DISK_USAGE_CHANGED,
    WORKSPACE_ERROR,
    RUNNER_ONLINE,
    RUNNER_OFFLINE,
    RUNNER_UPDATE_CHANGED,
    PROCESS_STATUS_CHANGED,
    PROCESS_REMOVED,
    TERMINAL_STARTED,
    TERMINAL_ATTACHED,
    TERMINAL_OUTPUT,
    TERMINAL_CLOSED,
    TERMINAL_ERROR,
    DESKTOP_STARTED,
    DESKTOP_STOPPED,
    DESKTOP_VIEWER_RELEASED,
    DESKTOP_CONTROL,
    FILES_LIST_RESULT,
    FILES_FIND_RESULT,
    HARNESS_PART_UPDATED,
    HARNESS_PERMISSION_REQUIRED,
    HARNESS_QUESTION_REQUIRED,
    HARNESS_SESSION_STATUS,
    HARNESS_SESSION_SUMMARY,
    HARNESS_CONVERSATIONS_CHANGED,
    HARNESS_STEER_QUEUE,
    HARNESS_SCHEDULED_MESSAGES,
    HARNESS_TODO_UPDATED,
    HARNESS_SUBTASK_STARTED,
    HARNESS_SUBTASK_FINISHED,
)


class ClientEvent(str, Generic[P]):
    """An event a /frontend client emits and the backend handles.

    The value is the event name; ``payload`` is the payload type.
    """

    payload: Any

    def __new__(cls, name: str, payload: Any) -> Self:
        """Name an event and attach its payload type."""
        event = super().__new__(cls, name)
        event.payload = payload
        return event


class ClientEventEmitter(Protocol):
    """Sends a ``ClientEvent`` with its payload, for example ``sio.emit``."""

    def __call__(self, event: ClientEvent[P], payload: P, /) -> Awaitable[None]:
        """Send *payload* as *event*."""
        ...


FRONTEND_SUBSCRIBE_WORKSPACE: Final = ClientEvent[WorkspaceSubscription]("frontend:subscribe_workspace", WorkspaceSubscription)
FRONTEND_UNSUBSCRIBE_WORKSPACE: Final = ClientEvent[WorkspaceSubscription]("frontend:unsubscribe_workspace", WorkspaceSubscription)
FRONTEND_TERMINAL_ATTACH: Final = ClientEvent[TerminalAttach]("frontend:terminal_attach", TerminalAttach)
FRONTEND_TERMINAL_INPUT: Final = ClientEvent[TerminalInput]("frontend:terminal_input", TerminalInput)
FRONTEND_TERMINAL_RESIZE: Final = ClientEvent[TerminalResize]("frontend:terminal_resize", TerminalResize)
FRONTEND_TERMINAL_CLOSE: Final = ClientEvent[TerminalClose]("frontend:terminal_close", TerminalClose)
FRONTEND_FILES_LIST: Final = ClientEvent[FilesList]("frontend:files_list", FilesList)
FRONTEND_FILES_FIND: Final = ClientEvent[FilesFind]("frontend:files_find", FilesFind)

#: Events clients emit on the /frontend namespace; none takes an ack.
CLIENT_EVENTS: Final = (
    FRONTEND_SUBSCRIBE_WORKSPACE,
    FRONTEND_UNSUBSCRIBE_WORKSPACE,
    FRONTEND_TERMINAL_ATTACH,
    FRONTEND_TERMINAL_INPUT,
    FRONTEND_TERMINAL_RESIZE,
    FRONTEND_TERMINAL_CLOSE,
    FRONTEND_FILES_LIST,
    FRONTEND_FILES_FIND,
)
