# Generated from contracts/realtime/runner.schema.json by
# scripts/contracts/realtime.py. Do not edit: change the schema and
# run `python scripts/contracts/realtime.py`.

from __future__ import annotations

from collections.abc import Awaitable, Mapping
from types import MappingProxyType
from typing import Any, Final, Generic, Literal, NotRequired, Protocol, TypeAlias, TypeVar

from typing_extensions import Self, TypedDict

JsonValue: TypeAlias = Any
"""
Any JSON value.
"""


JsonObject: TypeAlias = dict[str, JsonValue]
"""
A JSON object whose keys the contract does not fix.
"""


class ArtifactEnsure(TypedDict):
    """
    Install the approved native runtime artifact into a workspace.
    """

    workspace_id: str
    request_id: str
    artifact_id: str
    version: str


class ArtifactEnsureResult(TypedDict, extra_items=JsonValue):
    """
    Outcome of workspace:artifact_ensure.
    """

    workspace_id: str
    request_id: str
    ok: bool
    error: NotRequired[str]
    code: NotRequired[Literal['runtime_damaged']]
    """
    Why provisioning failed, when clients act on it: runtime_damaged means the workspace holds a damaged runtime that a fresh copy could not replace.
    """
    path: NotRequired[str]
    version: NotRequired[str]
    platform: NotRequired[str]
    artifact_id: NotRequired[str]


class BackgroundProcess(TypedDict, extra_items=JsonValue):
    """
    State of one background process.
    """

    process_id: str
    status: NotRequired[str]
    pid: NotRequired[int | None]
    exit_code: NotRequired[int | None]
    log_path: NotRequired[str]
    exit_path: NotRequired[str]
    run_count: NotRequired[int]


CommandAck: TypeAlias = dict[str, JsonValue]
"""
Acknowledgement of a lifecycle command delivered with a call.
"""


class DesktopClipboardAck(TypedDict):
    """
    Clipboard outcome.
    """

    ok: bool
    text: NotRequired[str]
    error: NotRequired[str]


class DesktopClipboardRead(TypedDict):
    """
    Read the desktop clipboard, optionally copying the selection first.
    """

    workspace_id: str
    copy_selection: NotRequired[bool]
    shift: NotRequired[bool]


class DesktopClipboardWrite(TypedDict):
    """
    Write plain text into the desktop clipboard.
    """

    workspace_id: str
    text: str


class DesktopProcess(TypedDict):
    """
    Live desktop process of a workspace (proxy routing and holders).
    """

    workspace_id: str
    port: int
    guest_ip: str
    viewer: bool
    computer_use: bool
    mcp: bool
    holder_count: int
    generation: int
    epoch: str


class DesktopProxyHttpRequest(TypedDict):
    """
    Fetch a static viewer asset from the guest desktop server.
    """

    workspace_id: str
    path: str


class DesktopProxyHttpResponse(TypedDict, extra_items=JsonValue):
    """
    Proxied HTTP response; the body is base64.
    """

    ok: NotRequired[bool]
    status: int
    headers: list[list[str]]
    """
    End-to-end response headers as [name, value] pairs; names may repeat.
    """
    body: str
    body_encoding: Literal['base64']
    error: NotRequired[str]


class DesktopProxyWsClose(TypedDict):
    """
    Close a desktop tunnel.
    """

    tunnel_id: str


class DesktopProxyWsClosed(TypedDict):
    """
    The guest side closed a desktop tunnel.
    """

    tunnel_id: str
    code: NotRequired[int]


class DesktopProxyWsFrame(TypedDict):
    """
    One guest WebSocket frame of a desktop tunnel: text, or base64 binary.
    """

    tunnel_id: str
    text: NotRequired[str]
    data: NotRequired[str]
    encoding: NotRequired[Literal['base64']]


class DesktopProxyWsOpen(TypedDict):
    """
    Open a desktop WebSocket tunnel.
    """

    workspace_id: str
    tunnel_id: str
    subprotocols: NotRequired[list[str]]


class DesktopProxyWsOpenAck(TypedDict, extra_items=JsonValue):
    """
    Tunnel handshake outcome.
    """

    ok: bool
    protocol: NotRequired[str | None]
    error: NotRequired[str]


class DesktopProxyWsSend(TypedDict):
    """
    One browser frame for a desktop tunnel: text, or base64 binary.
    """

    tunnel_id: str
    text: NotRequired[str]
    data: NotRequired[str]
    encoding: NotRequired[Literal['base64']]


class DesktopStarted(TypedDict):
    """
    A viewer lease is held and the desktop process runs.
    """

    task_id: str
    workspace_id: str
    port: int
    guest_ip: str
    viewer: bool
    computer_use: bool
    mcp: bool
    holder_count: int
    generation: int
    epoch: str
    ok: NotRequired[bool]
    display: NotRequired[str]
    xauthority: NotRequired[str]
    lease_ttl_seconds: NotRequired[int]
    renew_interval_seconds: NotRequired[int]
    viewer_held: NotRequired[bool]
    computer_use_active: NotRequired[bool]
    mcp_active: NotRequired[bool]
    active: NotRequired[bool]
    lease_state: NotRequired[str]
    revision: NotRequired[int]
    stopped: NotRequired[bool]
    process_alive: NotRequired[bool]


class DesktopStopped(TypedDict):
    """
    The desktop process of a workspace ended.
    """

    task_id: NotRequired[str]
    workspace_id: str
    generation: int
    epoch: str
    ok: NotRequired[bool]
    display: NotRequired[str]
    xauthority: NotRequired[str]
    lease_ttl_seconds: NotRequired[int]
    renew_interval_seconds: NotRequired[int]
    viewer_held: NotRequired[bool]
    computer_use_active: NotRequired[bool]
    mcp_active: NotRequired[bool]
    active: NotRequired[bool]
    lease_state: NotRequired[str]
    revision: NotRequired[int]
    stopped: NotRequired[bool]
    process_alive: NotRequired[bool]
    viewer: NotRequired[bool]
    computer_use: NotRequired[bool]
    mcp: NotRequired[bool]
    holder_count: NotRequired[int]


class DesktopViewerReleased(TypedDict):
    """
    The viewer lease ended while another holder keeps the desktop.
    """

    task_id: NotRequired[str]
    workspace_id: str
    viewer: bool
    computer_use: bool
    mcp: bool
    holder_count: int
    generation: int
    epoch: str
    ok: NotRequired[bool]
    display: NotRequired[str]
    xauthority: NotRequired[str]
    lease_ttl_seconds: NotRequired[int]
    renew_interval_seconds: NotRequired[int]
    viewer_held: NotRequired[bool]
    computer_use_active: NotRequired[bool]
    mcp_active: NotRequired[bool]
    active: NotRequired[bool]
    lease_state: NotRequired[str]
    revision: NotRequired[int]
    stopped: NotRequired[bool]
    process_alive: NotRequired[bool]


class DesktopViewerTask(TypedDict):
    """
    Hold (task:start_desktop) or release (task:stop_desktop) a viewer lease.
    """

    task_id: str
    workspace_id: str
    lease_id: str
    kind: Literal['viewer']
    owner_id: str
    revision: int
    epoch: str
    desktop_width: NotRequired[int]
    desktop_height: NotRequired[int]


class FileEntry(TypedDict):
    """
    One directory entry.
    """

    name: str
    path: str
    type: Literal['file', 'directory']
    size: int


class FilesEditorAck(TypedDict, extra_items=JsonValue):
    """
    Editor read/write outcome (content and revision on success).
    """

    ok: bool
    code: NotRequired[str]
    message: NotRequired[str]


class FilesEditorRead(TypedDict):
    """
    Read a text file for the editor.
    """

    workspace_id: str
    path: str


class FilesEditorWrite(TypedDict):
    """
    Save a text file if its revision is unchanged.
    """

    workspace_id: str
    path: str
    content: str
    expected_revision: str | None


class FilesFind(TypedDict):
    """
    Search file names for the file explorer.
    """

    workspace_id: str
    request_id: str
    query: str
    limit: NotRequired[int]


class FilesList(TypedDict):
    """
    List a directory for the file explorer.
    """

    workspace_id: str
    request_id: str
    path: NotRequired[str]


class FilesListResult(TypedDict):
    """
    Directory listing for the file explorer.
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


class GitOperation(TypedDict):
    """
    Run one git operation in a workspace repository.
    """

    workspace_id: str
    request_id: str
    operation: str
    args: NotRequired[JsonObject]
    repo_path: NotRequired[str | None]


class GitOperationResult(TypedDict, extra_items=JsonValue):
    """
    Outcome of git:operation; operation-specific keys beside the echo.
    """

    workspace_id: str
    request_id: str
    operation: str
    ok: NotRequired[bool]
    code: NotRequired[str]
    message: NotRequired[str]


class HarnessCancel(TypedDict):
    """
    Cancel a harness or git request by id.
    """

    workspace_id: NotRequired[str]
    request_id: str


class HarnessDesktopAction(TypedDict):
    """
    Desktop lease, input or recording action for the harness.
    """

    workspace_id: str
    request_id: str
    action: str
    args: NotRequired[JsonObject]


class HarnessDesktopActionResult(TypedDict, extra_items=JsonValue):
    """
    Outcome of a desktop action; action-specific keys beside the echo.
    """

    workspace_id: str
    request_id: str
    ok: NotRequired[bool]
    error: NotRequired[str]
    code: NotRequired[str]
    """
    Machine-readable reason of the error; interrupted: the runner restarted and cannot tell whether the request took effect.
    """


class HarnessExecWait(TypedDict):
    """
    Run a command and reply with its output.
    """

    workspace_id: str
    request_id: str
    command: list[str] | str
    """
    An argv list, or a shell command line.
    """
    workdir: NotRequired[str]
    env: NotRequired[dict[str, str]]
    timeout: NotRequired[float | None]


class HarnessExecWaitResult(TypedDict):
    """
    Result of harness:exec_wait: exit code and output, or an error.
    """

    workspace_id: str
    request_id: str
    exit_code: NotRequired[int]
    stdout: NotRequired[str]
    stderr: NotRequired[str]
    error: NotRequired[str]
    code: NotRequired[str]
    """
    Machine-readable reason of the error; interrupted: the runner restarted and cannot tell whether the request took effect.
    """


class HarnessList(TypedDict):
    """
    List a directory for the harness.
    """

    workspace_id: str
    request_id: str
    path: str


class HarnessListEntry(TypedDict):
    """
    One directory entry of harness:list.
    """

    name: str
    path: str
    is_dir: bool
    size: int


class HarnessListResult(TypedDict):
    """
    Directory listing for the harness.
    """

    workspace_id: str
    request_id: str
    path: str
    entries: list[HarnessListEntry]
    error: NotRequired[str]
    code: NotRequired[str]
    """
    Machine-readable reason of the error; interrupted: the runner restarted and cannot tell whether the request took effect.
    """


class HarnessReadFile(TypedDict):
    """
    Read a file for the harness (inline or chunked reply).
    """

    workspace_id: str
    request_id: str
    path: str
    max_size: NotRequired[int | None]
    """
    Raw byte limit; null reads up to FILE_READ_DEFAULT_BYTES.
    """


class HarnessReadFileChunk(TypedDict):
    """
    One ordered base64 slice of a large read (FILE_CHUNK_B64_SIZE chars max).
    """

    workspace_id: str
    request_id: str
    path: str
    size: NotRequired[int]
    truncated: NotRequired[bool]
    mime_type: NotRequired[str]
    index: int
    total_chunks: int
    content: str


class HarnessReadFileResult(TypedDict):
    """
    Inline base64 content, or the metadata after the last chunk, or an error.
    """

    workspace_id: str
    request_id: str
    path: str
    size: NotRequired[int]
    truncated: NotRequired[bool]
    mime_type: NotRequired[str]
    content: NotRequired[str]
    """
    Base64; empty when chunked.
    """
    chunked: NotRequired[bool]
    total_chunks: NotRequired[int]
    error: NotRequired[str]
    code: NotRequired[str]
    """
    Machine-readable reason of the error; interrupted: the runner restarted and cannot tell whether the request took effect.
    """


class HarnessWriteFileChunk(TypedDict):
    """
    One ordered base64 slice of a harness write.
    """

    workspace_id: str
    request_id: str
    path: str
    index: int
    total_chunks: int
    content: str


class HarnessWriteFileFinish(TypedDict):
    """
    Finish a chunked harness write.
    """

    workspace_id: str
    request_id: str
    path: str
    total_chunks: NotRequired[int]
    """
    Repeats the announced count; the runner checks it when present.
    """
    size: NotRequired[int]


class HarnessWriteFileResult(TypedDict):
    """
    Outcome of a chunked harness write.
    """

    workspace_id: str
    request_id: str
    path: str
    ok: NotRequired[bool]
    error: NotRequired[str]
    code: NotRequired[str]
    """
    Machine-readable reason of the error; interrupted: the runner restarted and cannot tell whether the request took effect.
    """


class HarnessWriteFileStart(TypedDict):
    """
    Announce a chunked harness write.
    """

    workspace_id: str
    request_id: str
    path: str
    total_chunks: int
    mode: NotRequired[int]


class HeartbeatWorkspace(TypedDict, extra_items=JsonValue):
    """
    Last observed state of one workspace the runner hosts.
    """

    workspace_id: str
    status: str
    desktop_epoch: NotRequired[str]
    desktop_generation: NotRequired[int | None]
    desktop_session_tracked: NotRequired[bool]
    desktop: NotRequired[JsonObject | None]
    processes: NotRequired[list[JsonObject]]


class ImageBuildProgress(TypedDict):
    """
    One log line of an image build.
    """

    build_job_id: str
    line: str
    task_id: str


class InventoryRefresh(TypedDict):
    """
    Ask for a fresh inventory scan.
    """


class LifecycleCommand(TypedDict, extra_items=JsonValue):
    """
    A durable lifecycle command; command-specific keys beside the identity.
    """

    operation_id: str
    attempt: int
    target: str
    runner_id: str
    task_id: str
    workspace_id: NotRequired[str]


class OperationEvidence(TypedDict, extra_items=JsonValue):
    """
    Runner evidence about a lifecycle attempt (journal state, outcome).
    """

    operation_id: NotRequired[str]
    attempt: NotRequired[int]
    target: NotRequired[str]
    runner_id: NotRequired[str]
    status: NotRequired[str]


class OperationIdentity(TypedDict, extra_items=JsonValue):
    """
    Exact identity of one lifecycle execution attempt.
    """

    operation_id: str
    attempt: int
    target: str
    runner_id: str


class OperationResult(TypedDict):
    """
    Durable terminal outcome of a lifecycle command, replayed until acked.
    """

    event: Literal[
        'workspace:created',
        'workspace:stopped',
        'workspace:resumed',
        'workspace:updated',
        'workspace:removed',
        'workspace:credentials_injected',
        'workspace:error',
        'image:built',
        'image:build_failed',
        'image_instance:created',
        'image_instance:failed',
        'image_instance:deleted',
        'image_instance:delete_failed',
    ]
    data: OperationIdentity


class ProcessGetResult(TypedDict):
    """
    Outcome of harness:process_get.
    """

    workspace_id: str
    request_id: str
    process: NotRequired[BackgroundProcess | None]
    process_id: NotRequired[str]
    error: NotRequired[str]
    code: NotRequired[str]
    """
    Machine-readable reason of the error; interrupted: the runner restarted and cannot tell whether the request took effect.
    """


class ProcessListResult(TypedDict):
    """
    Outcome of harness:process_list or harness:process_verify.
    """

    workspace_id: str
    request_id: str
    processes: list[BackgroundProcess]
    error: NotRequired[str]
    code: NotRequired[str]
    """
    Machine-readable reason of the error; interrupted: the runner restarted and cannot tell whether the request took effect.
    """


class ProcessRequest(TypedDict):
    """
    Address the background processes of a workspace (list) or one of them.
    """

    workspace_id: str
    request_id: str
    process_id: NotRequired[str]


class ProcessStart(TypedDict):
    """
    Start a background process.
    """

    workspace_id: str
    request_id: str
    process_id: str
    command: str
    workdir: NotRequired[str]
    env: NotRequired[dict[str, str] | None]
    name: NotRequired[str]
    log_path: str
    exit_path: str
    run_count: NotRequired[int]


class ProcessStartResult(TypedDict):
    """
    Outcome of harness:process_start.
    """

    workspace_id: str
    request_id: str
    process_id: str
    pid: NotRequired[int]
    log_path: NotRequired[str]
    exit_path: NotRequired[str]
    status: NotRequired[str]
    run_count: NotRequired[int]
    error: NotRequired[str]
    code: NotRequired[str]
    """
    Machine-readable reason of the error; interrupted: the runner restarted and cannot tell whether the request took effect.
    """


class ProcessStopResult(TypedDict, extra_items=JsonValue):
    """
    Outcome of harness:process_stop.
    """

    workspace_id: str
    request_id: str
    process_id: NotRequired[str]
    stopped: NotRequired[bool]
    error: NotRequired[str]
    code: NotRequired[str]
    """
    Machine-readable reason of the error; interrupted: the runner restarted and cannot tell whether the request took effect.
    """


class ProcessVerify(TypedDict):
    """
    Verify and reattach the background processes the backend expects.
    """

    workspace_id: str
    request_id: str
    expected: list[JsonObject]


class RequestAck(TypedDict):
    """
    The replies of these requests arrived; the runner may drop them.
    """

    request_ids: list[str]


class RunnerHeartbeat(TypedDict):
    """
    Transport liveness, optionally with observed workspace states.
    """

    workspaces: list[HeartbeatWorkspace]
    workspace_states_observed: bool
    """
    False on liveness-only ticks: workspaces repeats the cached list.
    """
    snapshot_complete: bool
    desktop_epoch: str
    inventory_epoch: NotRequired[str]
    inventory_sequence: NotRequired[int]


class DesktopLeases(TypedDict):
    """
    Desktop lease fencing of this runner process.
    """

    epoch: str


class RunnerUpdate(TypedDict):
    """
    Update the runner to a version. The runner fetches and verifies the release itself. This call never changes: every older runner must understand it.
    """

    request_id: str
    version: str


class RunnerUpdateAck(TypedDict):
    """
    Whether the runner accepted the update.
    """

    ok: bool
    error: NotRequired[str]


class RunnerUpdateState(TypedDict):
    """
    Progress or outcome of a runner self-update.
    """

    state: Literal['waiting', 'preparing', 'switching', 'done', 'failed']
    """
    waiting: for running image builds and captures.
    """
    target: str
    """
    Version the update installs.
    """
    reason: NotRequired[str]
    """
    Why the update failed, without secrets or paths.
    """


class StorageFilesystem(TypedDict, closed=True):
    """
    Capacity of one host filesystem that holds runtime storage.
    """

    filesystem_id: str
    path: str
    capacity_bytes: int
    available_bytes: int
    used_bytes: int


class StorageResource(TypedDict, closed=True):
    """
    One observed storage object; a null size is unknown, never zero.
    """

    resource_id: str
    """
    Physical identity (path or libvirt name).
    """
    kind: str
    managed: bool
    """
    Created and owned by this runner.
    """
    aliases: list[str]
    """
    Other physical identities of the same object.
    """
    dependencies: list[str]
    """
    Resource ids this one needs (a qcow2 backing file, a seed).
    """
    state: str
    allocated_bytes: int | None
    logical_bytes: int | None
    virtual_bytes: int | None
    shared_bytes: int | None
    reclaimable_bytes: int | None
    provenance: str
    """
    How the runner knows the resource (inspection, journal, ...).
    """
    metadata: JsonObject


class StreamClose(TypedDict):
    """
    Half-close (eof) or close a stream.
    """

    workspace_id: str
    connection_id: str
    eof: NotRequired[bool]


class StreamClosed(TypedDict):
    """
    A byte stream ended.
    """

    connection_id: str
    workspace_id: str
    closed: NotRequired[bool]
    exit_code: NotRequired[int]
    error: NotRequired[str]


class StreamControlAck(TypedDict):
    """
    Outcome of a stream control call.
    """

    ok: bool
    connection_id: str
    workspace_id: str
    eof: NotRequired[bool]
    closed: NotRequired[bool]
    direct: NotRequired[bool]
    """
    Whether a started TCP stream needs no process in the workspace.
    """
    error: NotRequired[str]
    resumed: NotRequired[bool]
    """
    The stream was already running under this connection id.
    """


class StreamInput(TypedDict):
    """
    Write stdin bytes to a stream.
    """

    workspace_id: str
    connection_id: str
    data: str
    """
    Base64 encoded bytes.
    """
    sequence: NotRequired[int]
    """
    Number of this write, from 1; a repeated number is applied once (streams.resume).
    """


class StreamOutput(TypedDict):
    """
    One stdout/stderr chunk of a byte stream; the backend acks each chunk.
    """

    connection_id: str
    workspace_id: str
    stream: Literal['stdout', 'stderr']
    data: str
    """
    Base64 encoded bytes.
    """
    position: NotRequired[int]
    """
    Offset of the first byte of data in this stream (streams.resume).
    """


class StreamOutputAck(TypedDict):
    """
    Whether the backend accepted a stream output chunk.
    """

    ok: bool
    error: NotRequired[str]
    closed: NotRequired[bool]
    """
    The owner closed the stream: the runner ends it. Any other refusal is retried.
    """


class StreamReplyAck(TypedDict):
    """
    Whether the backend accepted a stream reply.
    """

    ok: bool
    error: NotRequired[str]
    closed: NotRequired[bool]
    """
    The owner closed the stream: the runner ends it. Any other refusal is retried.
    """


class StreamStart(TypedDict):
    """
    Start a process or TCP byte stream.
    """

    workspace_id: str
    connection_id: str
    kind: Literal['process', 'tcp']
    command: NotRequired[list[str]]
    workdir: NotRequired[str]
    env: NotRequired[dict[str, str]]
    owner: NotRequired[JsonObject]
    process_profile: NotRequired[str]
    host: NotRequired[str]
    port: NotRequired[int]
    tls: NotRequired[bool]
    server_hostname: NotRequired[str | None]


class TerminalAttach(TypedDict):
    """
    Attach a client of the owner to a running PTY; output follows from the position.
    """

    workspace_id: str
    terminal_id: str
    owner: str
    position: NotRequired[int | None]
    """
    Next output byte the client needs; null: everything still kept.
    """


class TerminalAttachAck(TypedDict):
    """
    Whether the PTY still runs and where its output continues.
    """

    ok: bool
    position: NotRequired[int]
    error: NotRequired[str]
    code: NotRequired[Literal['unknown']]
    """
    unknown: the terminal is gone.
    """


class TerminalClose(TypedDict):
    """
    Close a PTY.
    """

    workspace_id: str
    terminal_id: str


class TerminalClosed(TypedDict):
    """
    A PTY ended (idle, evicted, detached, closed or exited).
    """

    workspace_id: str
    terminal_id: str
    reason: str


class TerminalInput(TypedDict):
    """
    Keyboard input for a PTY.
    """

    workspace_id: str
    terminal_id: str
    data: str
    """
    Base64 encoded bytes.
    """


class TerminalLease(TypedDict):
    """
    A terminal a frontend client is still attached to.
    """

    terminal_id: str
    workspace_id: str


class TerminalOutput(TypedDict):
    """
    PTY output.
    """

    workspace_id: str
    terminal_id: str
    data: str
    """
    Base64 encoded bytes.
    """
    position: NotRequired[int]
    """
    Offset of the first byte of data in the terminal's output.
    """


class TerminalRenew(TypedDict):
    """
    Extend the leases of attached terminals.
    """

    terminals: list[TerminalLease]


class TerminalResize(TypedDict):
    """
    Resize a PTY.
    """

    workspace_id: str
    terminal_id: str
    cols: int
    rows: int


class TerminalStart(TypedDict):
    """
    Start a PTY.
    """

    task_id: str
    workspace_id: str
    cols: NotRequired[int]
    rows: NotRequired[int]
    owner: NotRequired[str]
    """
    Opaque id of the user the terminal belongs to.
    """


class TerminalStarted(TypedDict):
    """
    A PTY started for a task:start_terminal request.
    """

    task_id: str
    workspace_id: str
    terminal_id: str
    position: NotRequired[int]
    """
    Offset of the next output byte.
    """


class VmMetric(TypedDict):
    """
    Host-observed counters of one workspace VM.
    """

    cpu_usage_percent: float
    ram_used_bytes: int
    ram_total_bytes: int
    disk_used_bytes: int
    disk_total_bytes: int
    guest_disk_used_bytes: NotRequired[int]
    guest_disk_free_bytes: NotRequired[int]
    guest_disk_total_bytes: NotRequired[int]


class WorkspaceError(TypedDict):
    """
    A direct (non-lifecycle) task failed on the runner.
    """

    task_id: str
    error: str


class FilesFindResult(TypedDict):
    """
    File name search result for the file explorer.
    """

    workspace_id: str
    request_id: str
    query: str
    paths: list[FoundFile]
    truncated: bool
    error: NotRequired[str]
    code: NotRequired[str]


class RunnerRegister(TypedDict):
    """
    First event after every (re)connect: the runner is ready for commands.
    """

    status: Literal['ready']
    inventory_epoch: str
    """
    Identity of this runner process's inventory scans.
    """
    desktop_leases: DesktopLeases
    """
    Desktop lease fencing of this runner process.
    """
    version: NotRequired[str]
    """
    Version of the runner; absent before 1.0.
    """
    capabilities: NotRequired[list[str]]
    """
    Optional behaviour this runner supports. The backend branches on these, never on the version: streams.resume, requests.replay, terminals.attach, runner.update.
    """
    update: NotRequired[RunnerUpdateState | None]
    """
    The last self-update of this host, if any.
    """


class RunnerSystemMetrics(TypedDict):
    """
    Host metrics sampled once per minute.
    """

    timestamp: str
    """
    ISO 8601 sample time.
    """
    cpu_usage_percent: float
    ram_used_bytes: int
    ram_total_bytes: int
    disk_used_bytes: int
    disk_total_bytes: int
    vm_metrics: dict[str, VmMetric]
    """
    Per workspace id.
    """


class RuntimeInventory(TypedDict, closed=True):
    """
    One runtime's observed storage graph (an inventory scan).
    """

    complete: bool
    """
    The scan saw every resource; only a complete scan proves an absence.
    """
    collected_at: str
    """
    ISO 8601 time of the scan, with a time zone.
    """
    resources: list[StorageResource]
    errors: list[str]
    """
    Why parts of the scan failed (no secrets, no guest output).
    """
    filesystems: list[StorageFilesystem]
    foreign_resource_count: int
    """
    Resources the runner does not manage, counted only.
    """


class RunnerInventory(TypedDict, extra_items=JsonValue):
    """
    Full scan of the runner's runtime resources (storage reconciliation).
    """

    schema_version: int
    complete: bool
    runtimes: list[RuntimeInventory]
    errors: NotRequired[list[str]]
    inventory_epoch: str
    inventory_sequence: int


# ---------------------------------------------------------------------------
# Event catalogue and constants (scripts/contracts/realtime.py)
# ---------------------------------------------------------------------------

P = TypeVar("P")
A = TypeVar("A")


class RunnerToBackendEvent(str, Generic[P]):
    """An event the runner emits and the backend handles.

    The value is the event name; ``payload`` is the payload type.
    """

    payload: Any

    def __new__(cls, name: str, payload: Any) -> Self:
        """Name an event and attach its payload type."""
        event = super().__new__(cls, name)
        event.payload = payload
        return event


class RunnerToBackendEventEmitter(Protocol):
    """Sends a ``RunnerToBackendEvent`` with its payload, for example ``sio.emit``."""

    def __call__(self, event: RunnerToBackendEvent[P], payload: P, /) -> Awaitable[None]:
        """Send *payload* as *event*."""
        ...


RUNNER_REGISTER: Final = RunnerToBackendEvent[RunnerRegister]("runner:register", RunnerRegister)
RUNNER_HEARTBEAT: Final = RunnerToBackendEvent[RunnerHeartbeat]("runner:heartbeat", RunnerHeartbeat)
RUNNER_INVENTORY: Final = RunnerToBackendEvent[RunnerInventory]("runner:inventory", RunnerInventory)
RUNNER_SYSTEM_METRICS: Final = RunnerToBackendEvent[RunnerSystemMetrics]("runner:system_metrics", RunnerSystemMetrics)
OPERATION_HEARTBEAT: Final = RunnerToBackendEvent[OperationIdentity]("operation:heartbeat", OperationIdentity)
OPERATION_INSPECTION: Final = RunnerToBackendEvent[OperationEvidence]("operation:inspection", OperationEvidence)
OPERATION_RESULT: Final = RunnerToBackendEvent[OperationResult]("operation:result", OperationResult)
WORKSPACE_ERROR: Final = RunnerToBackendEvent[WorkspaceError]("workspace:error", WorkspaceError)
TERMINAL_STARTED: Final = RunnerToBackendEvent[TerminalStarted]("terminal:started", TerminalStarted)
TERMINAL_OUTPUT: Final = RunnerToBackendEvent[TerminalOutput]("terminal:output", TerminalOutput)
TERMINAL_CLOSED: Final = RunnerToBackendEvent[TerminalClosed]("terminal:closed", TerminalClosed)
DESKTOP_STARTED: Final = RunnerToBackendEvent[DesktopStarted]("desktop:started", DesktopStarted)
DESKTOP_PROCESS: Final = RunnerToBackendEvent[DesktopProcess]("desktop:process", DesktopProcess)
DESKTOP_STOPPED: Final = RunnerToBackendEvent[DesktopStopped]("desktop:stopped", DesktopStopped)
DESKTOP_VIEWER_RELEASED: Final = RunnerToBackendEvent[DesktopViewerReleased]("desktop:viewer_released", DesktopViewerReleased)
DESKTOP_PROXY_WS_FRAME: Final = RunnerToBackendEvent[DesktopProxyWsFrame]("desktop:proxy_ws_frame", DesktopProxyWsFrame)
DESKTOP_PROXY_WS_CLOSED: Final = RunnerToBackendEvent[DesktopProxyWsClosed]("desktop:proxy_ws_closed", DesktopProxyWsClosed)
FILES_LIST_RESULT: Final = RunnerToBackendEvent[FilesListResult]("files:list_result", FilesListResult)
FILES_FIND_RESULT: Final = RunnerToBackendEvent[FilesFindResult]("files:find_result", FilesFindResult)
IMAGE_BUILD_PROGRESS: Final = RunnerToBackendEvent[ImageBuildProgress]("image:build_progress", ImageBuildProgress)
HARNESS_EXEC_WAIT_RESULT: Final = RunnerToBackendEvent[HarnessExecWaitResult]("harness:exec_wait_result", HarnessExecWaitResult)
HARNESS_READ_FILE_RESULT: Final = RunnerToBackendEvent[HarnessReadFileResult]("harness:read_file_result", HarnessReadFileResult)
HARNESS_READ_FILE_CHUNK: Final = RunnerToBackendEvent[HarnessReadFileChunk]("harness:read_file_chunk", HarnessReadFileChunk)
HARNESS_WRITE_FILE_RESULT: Final = RunnerToBackendEvent[HarnessWriteFileResult]("harness:write_file_result", HarnessWriteFileResult)
HARNESS_LIST_RESULT: Final = RunnerToBackendEvent[HarnessListResult]("harness:list_result", HarnessListResult)
HARNESS_DESKTOP_ACTION_RESULT: Final = RunnerToBackendEvent[HarnessDesktopActionResult]("harness:desktop_action_result", HarnessDesktopActionResult)
WORKSPACE_ARTIFACT_ENSURE_RESULT: Final = RunnerToBackendEvent[ArtifactEnsureResult]("workspace:artifact_ensure_result", ArtifactEnsureResult)
GIT_OPERATION_RESULT: Final = RunnerToBackendEvent[GitOperationResult]("git:operation_result", GitOperationResult)
HARNESS_PROCESS_START_RESULT: Final = RunnerToBackendEvent[ProcessStartResult]("harness:process_start_result", ProcessStartResult)
HARNESS_PROCESS_LIST_RESULT: Final = RunnerToBackendEvent[ProcessListResult]("harness:process_list_result", ProcessListResult)
HARNESS_PROCESS_GET_RESULT: Final = RunnerToBackendEvent[ProcessGetResult]("harness:process_get_result", ProcessGetResult)
HARNESS_PROCESS_STOP_RESULT: Final = RunnerToBackendEvent[ProcessStopResult]("harness:process_stop_result", ProcessStopResult)
HARNESS_PROCESS_VERIFY_RESULT: Final = RunnerToBackendEvent[ProcessListResult]("harness:process_verify_result", ProcessListResult)
RUNNER_UPDATE_STATUS: Final = RunnerToBackendEvent[RunnerUpdateState]("runner:update_status", RunnerUpdateState)

#: Events the runner emits and the backend handles.
RUNNER_TO_BACKEND: Final = (
    RUNNER_REGISTER,
    RUNNER_HEARTBEAT,
    RUNNER_INVENTORY,
    RUNNER_SYSTEM_METRICS,
    OPERATION_HEARTBEAT,
    OPERATION_INSPECTION,
    OPERATION_RESULT,
    WORKSPACE_ERROR,
    TERMINAL_STARTED,
    TERMINAL_OUTPUT,
    TERMINAL_CLOSED,
    DESKTOP_STARTED,
    DESKTOP_PROCESS,
    DESKTOP_STOPPED,
    DESKTOP_VIEWER_RELEASED,
    DESKTOP_PROXY_WS_FRAME,
    DESKTOP_PROXY_WS_CLOSED,
    FILES_LIST_RESULT,
    FILES_FIND_RESULT,
    IMAGE_BUILD_PROGRESS,
    HARNESS_EXEC_WAIT_RESULT,
    HARNESS_READ_FILE_RESULT,
    HARNESS_READ_FILE_CHUNK,
    HARNESS_WRITE_FILE_RESULT,
    HARNESS_LIST_RESULT,
    HARNESS_DESKTOP_ACTION_RESULT,
    WORKSPACE_ARTIFACT_ENSURE_RESULT,
    GIT_OPERATION_RESULT,
    HARNESS_PROCESS_START_RESULT,
    HARNESS_PROCESS_LIST_RESULT,
    HARNESS_PROCESS_GET_RESULT,
    HARNESS_PROCESS_STOP_RESULT,
    HARNESS_PROCESS_VERIFY_RESULT,
    RUNNER_UPDATE_STATUS,
)


class RunnerToBackendCall(str, Generic[P, A]):
    """An event the runner sends with an ack callback the backend answers.

    The value is the event name; ``payload`` and ``ack`` are the payload types.
    """

    payload: Any
    ack: Any

    def __new__(cls, name: str, payload: Any, ack: Any) -> Self:
        """Name an event and attach its payload and ack types."""
        event = super().__new__(cls, name)
        event.payload = payload
        event.ack = ack
        return event


WORKSPACE_STREAM_OUTPUT: Final = RunnerToBackendCall[StreamOutput, StreamOutputAck](
    "workspace:stream_output", StreamOutput, StreamOutputAck
)
WORKSPACE_STREAM_CLOSED: Final = RunnerToBackendCall[StreamClosed, StreamReplyAck](
    "workspace:stream_closed", StreamClosed, StreamReplyAck
)

#: Events the runner sends with an acknowledgement callback (payload and the backend's ack).
RUNNER_TO_BACKEND_CALLS: Final = (
    WORKSPACE_STREAM_OUTPUT,
    WORKSPACE_STREAM_CLOSED,
)


class BackendToRunnerEvent(str, Generic[P]):
    """An event the backend emits and the runner handles.

    The value is the event name; ``payload`` is the payload type.
    """

    payload: Any

    def __new__(cls, name: str, payload: Any) -> Self:
        """Name an event and attach its payload type."""
        event = super().__new__(cls, name)
        event.payload = payload
        return event


class BackendToRunnerEventEmitter(Protocol):
    """Sends a ``BackendToRunnerEvent`` with its payload, for example ``sio.emit``."""

    def __call__(self, event: BackendToRunnerEvent[P], payload: P, /) -> Awaitable[None]:
        """Send *payload* as *event*."""
        ...


OPERATION_ACK: Final = BackendToRunnerEvent[OperationIdentity]("operation:ack", OperationIdentity)
OPERATION_INSPECT_REQUEST: Final = BackendToRunnerEvent[OperationIdentity]("operation:inspect_request", OperationIdentity)
INVENTORY_REFRESH: Final = BackendToRunnerEvent[InventoryRefresh]("inventory:refresh", InventoryRefresh)
TASK_START_TERMINAL: Final = BackendToRunnerEvent[TerminalStart]("task:start_terminal", TerminalStart)
TERMINAL_INPUT: Final = BackendToRunnerEvent[TerminalInput]("terminal:input", TerminalInput)
TERMINAL_RESIZE: Final = BackendToRunnerEvent[TerminalResize]("terminal:resize", TerminalResize)
TERMINAL_CLOSE: Final = BackendToRunnerEvent[TerminalClose]("terminal:close", TerminalClose)
TERMINAL_RENEW: Final = BackendToRunnerEvent[TerminalRenew]("terminal:renew", TerminalRenew)
TASK_START_DESKTOP: Final = BackendToRunnerEvent[DesktopViewerTask]("task:start_desktop", DesktopViewerTask)
TASK_STOP_DESKTOP: Final = BackendToRunnerEvent[DesktopViewerTask]("task:stop_desktop", DesktopViewerTask)
DESKTOP_PROXY_WS_SEND: Final = BackendToRunnerEvent[DesktopProxyWsSend]("desktop:proxy_ws_send", DesktopProxyWsSend)
DESKTOP_PROXY_WS_CLOSE: Final = BackendToRunnerEvent[DesktopProxyWsClose]("desktop:proxy_ws_close", DesktopProxyWsClose)
HARNESS_DESKTOP_ACTION: Final = BackendToRunnerEvent[HarnessDesktopAction]("harness:desktop_action", HarnessDesktopAction)
FILES_LIST: Final = BackendToRunnerEvent[FilesList]("files:list", FilesList)
FILES_FIND: Final = BackendToRunnerEvent[FilesFind]("files:find", FilesFind)
HARNESS_READ_FILE: Final = BackendToRunnerEvent[HarnessReadFile]("harness:read_file", HarnessReadFile)
HARNESS_WRITE_FILE_START: Final = BackendToRunnerEvent[HarnessWriteFileStart]("harness:write_file_start", HarnessWriteFileStart)
HARNESS_WRITE_FILE_CHUNK: Final = BackendToRunnerEvent[HarnessWriteFileChunk]("harness:write_file_chunk", HarnessWriteFileChunk)
HARNESS_WRITE_FILE_FINISH: Final = BackendToRunnerEvent[HarnessWriteFileFinish]("harness:write_file_finish", HarnessWriteFileFinish)
HARNESS_LIST: Final = BackendToRunnerEvent[HarnessList]("harness:list", HarnessList)
HARNESS_EXEC_WAIT: Final = BackendToRunnerEvent[HarnessExecWait]("harness:exec_wait", HarnessExecWait)
WORKSPACE_ARTIFACT_ENSURE: Final = BackendToRunnerEvent[ArtifactEnsure]("workspace:artifact_ensure", ArtifactEnsure)
HARNESS_PROCESS_START: Final = BackendToRunnerEvent[ProcessStart]("harness:process_start", ProcessStart)
HARNESS_PROCESS_LIST: Final = BackendToRunnerEvent[ProcessRequest]("harness:process_list", ProcessRequest)
HARNESS_PROCESS_GET: Final = BackendToRunnerEvent[ProcessRequest]("harness:process_get", ProcessRequest)
HARNESS_PROCESS_STOP: Final = BackendToRunnerEvent[ProcessRequest]("harness:process_stop", ProcessRequest)
HARNESS_PROCESS_VERIFY: Final = BackendToRunnerEvent[ProcessVerify]("harness:process_verify", ProcessVerify)
HARNESS_CANCEL: Final = BackendToRunnerEvent[HarnessCancel]("harness:cancel", HarnessCancel)
GIT_OPERATION: Final = BackendToRunnerEvent[GitOperation]("git:operation", GitOperation)
REQUEST_ACK: Final = BackendToRunnerEvent[RequestAck]("request:ack", RequestAck)

#: Events the backend emits and the runner handles.
BACKEND_TO_RUNNER: Final = (
    OPERATION_ACK,
    OPERATION_INSPECT_REQUEST,
    INVENTORY_REFRESH,
    TASK_START_TERMINAL,
    TERMINAL_INPUT,
    TERMINAL_RESIZE,
    TERMINAL_CLOSE,
    TERMINAL_RENEW,
    TASK_START_DESKTOP,
    TASK_STOP_DESKTOP,
    DESKTOP_PROXY_WS_SEND,
    DESKTOP_PROXY_WS_CLOSE,
    HARNESS_DESKTOP_ACTION,
    FILES_LIST,
    FILES_FIND,
    HARNESS_READ_FILE,
    HARNESS_WRITE_FILE_START,
    HARNESS_WRITE_FILE_CHUNK,
    HARNESS_WRITE_FILE_FINISH,
    HARNESS_LIST,
    HARNESS_EXEC_WAIT,
    WORKSPACE_ARTIFACT_ENSURE,
    HARNESS_PROCESS_START,
    HARNESS_PROCESS_LIST,
    HARNESS_PROCESS_GET,
    HARNESS_PROCESS_STOP,
    HARNESS_PROCESS_VERIFY,
    HARNESS_CANCEL,
    GIT_OPERATION,
    REQUEST_ACK,
)


class BackendToRunnerCall(str, Generic[P, A]):
    """An event the backend sends with sio.call; the runner's handler answers.

    The value is the event name; ``payload`` and ``ack`` are the payload types.
    """

    payload: Any
    ack: Any

    def __new__(cls, name: str, payload: Any, ack: Any) -> Self:
        """Name an event and attach its payload and ack types."""
        event = super().__new__(cls, name)
        event.payload = payload
        event.ack = ack
        return event


TASK_CREATE_WORKSPACE: Final = BackendToRunnerCall[LifecycleCommand, CommandAck](
    "task:create_workspace", LifecycleCommand, CommandAck
)
TASK_CREATE_WORKSPACE_FROM_IMAGE_INSTANCE: Final = BackendToRunnerCall[LifecycleCommand, CommandAck](
    "task:create_workspace_from_image_instance", LifecycleCommand, CommandAck
)
TASK_STOP_WORKSPACE: Final = BackendToRunnerCall[LifecycleCommand, CommandAck](
    "task:stop_workspace", LifecycleCommand, CommandAck
)
TASK_RESUME_WORKSPACE: Final = BackendToRunnerCall[LifecycleCommand, CommandAck](
    "task:resume_workspace", LifecycleCommand, CommandAck
)
TASK_UPDATE_WORKSPACE: Final = BackendToRunnerCall[LifecycleCommand, CommandAck](
    "task:update_workspace", LifecycleCommand, CommandAck
)
TASK_REMOVE_WORKSPACE: Final = BackendToRunnerCall[LifecycleCommand, CommandAck](
    "task:remove_workspace", LifecycleCommand, CommandAck
)
TASK_INJECT_CREDENTIALS: Final = BackendToRunnerCall[LifecycleCommand, CommandAck](
    "task:inject_credentials", LifecycleCommand, CommandAck
)
TASK_BUILD_IMAGE: Final = BackendToRunnerCall[LifecycleCommand, CommandAck](
    "task:build_image", LifecycleCommand, CommandAck
)
TASK_CREATE_IMAGE_INSTANCE: Final = BackendToRunnerCall[LifecycleCommand, CommandAck](
    "task:create_image_instance", LifecycleCommand, CommandAck
)
TASK_DELETE_IMAGE_INSTANCE: Final = BackendToRunnerCall[LifecycleCommand, CommandAck](
    "task:delete_image_instance", LifecycleCommand, CommandAck
)
OPERATION_INSPECT: Final = BackendToRunnerCall[OperationIdentity, OperationEvidence](
    "operation:inspect", OperationIdentity, OperationEvidence
)
OPERATION_SEAL: Final = BackendToRunnerCall[OperationIdentity, OperationEvidence](
    "operation:seal", OperationIdentity, OperationEvidence
)
DESKTOP_CLIPBOARD_WRITE: Final = BackendToRunnerCall[DesktopClipboardWrite, DesktopClipboardAck](
    "desktop:clipboard_write", DesktopClipboardWrite, DesktopClipboardAck
)
DESKTOP_CLIPBOARD_READ: Final = BackendToRunnerCall[DesktopClipboardRead, DesktopClipboardAck](
    "desktop:clipboard_read", DesktopClipboardRead, DesktopClipboardAck
)
DESKTOP_PROXY_HTTP_REQUEST: Final = BackendToRunnerCall[DesktopProxyHttpRequest, DesktopProxyHttpResponse](
    "desktop:proxy_http_request", DesktopProxyHttpRequest, DesktopProxyHttpResponse
)
DESKTOP_PROXY_WS_OPEN: Final = BackendToRunnerCall[DesktopProxyWsOpen, DesktopProxyWsOpenAck](
    "desktop:proxy_ws_open", DesktopProxyWsOpen, DesktopProxyWsOpenAck
)
FILES_EDITOR_READ: Final = BackendToRunnerCall[FilesEditorRead, FilesEditorAck](
    "files:editor_read", FilesEditorRead, FilesEditorAck
)
FILES_EDITOR_WRITE: Final = BackendToRunnerCall[FilesEditorWrite, FilesEditorAck](
    "files:editor_write", FilesEditorWrite, FilesEditorAck
)
WORKSPACE_STREAM_START: Final = BackendToRunnerCall[StreamStart, StreamControlAck](
    "workspace:stream_start", StreamStart, StreamControlAck
)
WORKSPACE_STREAM_INPUT: Final = BackendToRunnerCall[StreamInput, StreamControlAck](
    "workspace:stream_input", StreamInput, StreamControlAck
)
WORKSPACE_STREAM_CLOSE: Final = BackendToRunnerCall[StreamClose, StreamControlAck](
    "workspace:stream_close", StreamClose, StreamControlAck
)
RUNNER_UPDATE: Final = BackendToRunnerCall[RunnerUpdate, RunnerUpdateAck](
    "runner:update", RunnerUpdate, RunnerUpdateAck
)
TERMINAL_ATTACH: Final = BackendToRunnerCall[TerminalAttach, TerminalAttachAck](
    "terminal:attach", TerminalAttach, TerminalAttachAck
)

#: Events the backend sends with sio.call (payload and the runner's ack).
BACKEND_TO_RUNNER_CALLS: Final = (
    TASK_CREATE_WORKSPACE,
    TASK_CREATE_WORKSPACE_FROM_IMAGE_INSTANCE,
    TASK_STOP_WORKSPACE,
    TASK_RESUME_WORKSPACE,
    TASK_UPDATE_WORKSPACE,
    TASK_REMOVE_WORKSPACE,
    TASK_INJECT_CREDENTIALS,
    TASK_BUILD_IMAGE,
    TASK_CREATE_IMAGE_INSTANCE,
    TASK_DELETE_IMAGE_INSTANCE,
    OPERATION_INSPECT,
    OPERATION_SEAL,
    DESKTOP_CLIPBOARD_WRITE,
    DESKTOP_CLIPBOARD_READ,
    DESKTOP_PROXY_HTTP_REQUEST,
    DESKTOP_PROXY_WS_OPEN,
    FILES_EDITOR_READ,
    FILES_EDITOR_WRITE,
    WORKSPACE_STREAM_START,
    WORKSPACE_STREAM_INPUT,
    WORKSPACE_STREAM_CLOSE,
    RUNNER_UPDATE,
    TERMINAL_ATTACH,
)

#: Largest Socket.IO message (one WebSocket frame) in either direction; larger payloads travel as chunk events. entrypoint.sh passes the same value to Uvicorn (--ws-max-size).
SOCKETIO_MAX_FRAME_BYTES: Final = 16777216

#: Base64 characters per harness:read_file_chunk / harness:write_file_chunk slice, a multiple of 4.
FILE_CHUNK_B64_SIZE: Final = 262144

#: Most slices of one chunked read: 100 MiB of raw bytes encode to about 534 slices.
FILE_READ_MAX_CHUNKS: Final = 560

#: Most slices of one harness write (about 12 MiB of raw bytes).
FILE_UPLOAD_MAX_CHUNKS: Final = 64

#: Largest harness write in raw bytes.
FILE_WRITE_MAX_BYTES: Final = 10485760

#: Largest harness read in raw bytes.
FILE_READ_MAX_BYTES: Final = 104857600

#: Harness read limit when a request names no max_size.
FILE_READ_DEFAULT_BYTES: Final = 5242880

#: Most expected processes one harness:process_verify may carry.
PROCESS_VERIFY_MAX_ENTRIES: Final = 100

#: Argument keys each git:operation accepts; the runner rejects any other key before running Git. The keys of this map are the git operations. author_name/author_email on commit are injected by the backend from the authenticated account, never taken from a Git client.
GIT_OPERATION_ARGS: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {
        "list_repos": frozenset(),
        "repo_snapshot": frozenset(),
        "repo_history": frozenset({"branch", "history_limit", "history_skip"}),
        "working_diff": frozenset(),
        "commit_details": frozenset({"commit"}),
        "file_content": frozenset({"path", "revision"}),
        "stage_patch": frozenset({"expected_index_revision", "expected_worktree_revision", "patch", "path"}),
        "unstage_patch": frozenset({"expected_head_revision", "expected_index_revision", "expected_worktree_revision", "old_path", "patch", "path"}),
        "discard_patch": frozenset({"expected_index_revision", "expected_worktree_revision", "patch", "path"}),
        "stage": frozenset({"paths"}),
        "unstage": frozenset({"paths"}),
        "discard": frozenset({"paths"}),
        "commit": frozenset({"author_email", "author_name", "message"}),
        "fetch": frozenset({"remote"}),
        "pull": frozenset({"branch", "remote"}),
        "push": frozenset({"remote", "set_upstream"}),
        "sync": frozenset({"remote"}),
        "checkout_branch": frozenset({"branch"}),
        "checkout_commit": frozenset({"commit"}),
        "checkout_remote_branch": frozenset({"local_name", "remote_ref"}),
        "create_branch": frozenset({"branch", "checkout", "start_point"}),
        "rename_branch": frozenset({"new_branch", "old_branch"}),
        "delete_branch": frozenset({"branch"}),
        "merge_into_current": frozenset({"branch", "message"}),
        "merge_current_into": frozenset({"message", "target"}),
        "merge_abort": frozenset(),
        "stash_apply": frozenset({"stash"}),
        "stash_pop": frozenset({"stash"}),
        "stash_drop": frozenset({"stash"}),
        "stash_branch": frozenset({"branch", "stash"}),
    }
)


def check_frame_size(encoded: str | bytes | list[str | bytes]) -> None:
    """Raise ``ValueError`` if an encoded Socket.IO message exceeds one frame.

    Engine.IO prefixes text messages with a one-byte packet type.
    """
    frames = encoded if isinstance(encoded, list) else [encoded]
    for frame in frames:
        size = len(frame)
        if isinstance(frame, str) and 4 * size >= SOCKETIO_MAX_FRAME_BYTES:
            size = len(frame.encode())  # only large frames need exact bytes
        if size + 1 > SOCKETIO_MAX_FRAME_BYTES:
            raise ValueError(
                f"Socket.IO message of {size} bytes exceeds the "
                f"{SOCKETIO_MAX_FRAME_BYTES} byte frame limit"
            )
