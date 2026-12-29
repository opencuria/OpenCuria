// Generated from contracts/realtime/frontend.schema.json by
// scripts/contracts/realtime.py. Do not edit: change the schema and
// run `python scripts/contracts/realtime.py`.

/**
 * Control-plane lifecycle status of a workspace (REST WorkspaceStatus).
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "WorkspaceStatus".
 */
export type WorkspaceStatus =
  | "creating"
  | "running"
  | "stopped"
  | "failed"
  | "pending_deletion"
  | "deleting"
  | "deleted"
  | "delete_failed";
/**
 * How far the owner shares a workspace with its organization's members (REST WorkspaceSharing).
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "WorkspaceSharing".
 */
export type WorkspaceSharing = "private" | "previews" | "use" | "manage";
/**
 * Blocking lifecycle operation running against a workspace (REST WorkspaceOperation).
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "WorkspaceOperation".
 */
export type WorkspaceOperation =
  | "creating"
  | "starting"
  | "stopping"
  | "restarting"
  | "removing"
  | "capturing_image"
  | "resetting"
  | "updating"
  | "synchronizing_credentials";
/**
 * Lifecycle status of a workspace background process (REST ProcessStatus).
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "ProcessStatus".
 */
export type ProcessStatus = "running" | "exited" | "killed" | "failed";
/**
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessPartState".
 */
export type HarnessPartState = "pending" | "running" | "completed" | "error";
/**
 * harness.permission_required: a gate opened or was decided.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessPermissionRequired".
 */
export type HarnessPermissionRequired =
  HarnessPermissionRequested | HarnessPermissionDecided;
/**
 * harness.question_required: a gate opened or settled.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessQuestionRequired".
 */
export type HarnessQuestionRequired =
  HarnessQuestionAsked | HarnessQuestionSettled;

/**
 * Socket.IO protocol between the backend and web/mobile clients (namespace '/frontend'). The catalogue is the set of root properties: server_events (backend to client) and client_events (client to backend), keyed by event name. Payload objects are open: receivers ignore keys the contract does not declare.
 */
export interface FrontendProtocol {
  server_events: ServerEvents;
  client_events: ClientEvents;
}
/**
 * Events the backend emits to clients of the /frontend namespace.
 */
export interface ServerEvents {
  "server:restarting": ServerRestarting;
  "workspace:status_changed": WorkspaceStatusChanged;
  "workspace:sharing_changed": WorkspaceSharingChanged;
  "workspace:operation_changed": WorkspaceOperationChanged;
  "workspace:disk_usage_changed": WorkspaceDiskUsageChanged;
  "workspace:error": WorkspaceError;
  "runner:online": RunnerConnectivity;
  "runner:offline": RunnerConnectivity;
  "runner:update_changed": RunnerUpdateChanged;
  "process:status_changed": ProcessStatusChanged;
  "process:removed": ProcessRemoved;
  "terminal:started": TerminalStarted;
  "terminal:attached": TerminalAttached;
  "terminal:output": TerminalOutput;
  "terminal:closed": TerminalClosed;
  "terminal:error": TerminalError;
  "desktop:started": DesktopStarted;
  "desktop:stopped": DesktopStopped;
  "desktop:viewer_released": DesktopViewerReleased;
  "desktop:control": DesktopControl;
  "files:list_result": FilesListResult;
  "files:find_result": FilesFindResult;
  "harness.part_updated": HarnessPartUpdated;
  "harness.permission_required": HarnessPermissionRequired;
  "harness.question_required": HarnessQuestionRequired;
  "harness.session_status": HarnessSessionStatus;
  "harness.session_summary": HarnessSessionSummary;
  "harness.conversations_changed": HarnessConversationsChanged;
  "harness.steer_queue": HarnessSteerQueue;
  "harness.scheduled_messages": HarnessScheduledMessages;
  "harness.todo_updated": HarnessTodoUpdated;
  "harness.subtask_started": HarnessSubtaskStarted;
  "harness.subtask_finished": HarnessSubtaskFinished;
}
/**
 * The API server is about to end this connection. Connect again at once; another one answers.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "ServerRestarting".
 */
export interface ServerRestarting {}
/**
 * A workspace changed its lifecycle status.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "WorkspaceStatusChanged".
 */
export interface WorkspaceStatusChanged {
  workspace_id: string;
  status: WorkspaceStatus;
  credentials_present?: boolean;
  task_id?: string;
}
/**
 * The owner changed how far a workspace is shared; clients reload it and their access to it.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "WorkspaceSharingChanged".
 */
export interface WorkspaceSharingChanged {
  workspace_id: string;
  sharing: WorkspaceSharing;
}
/**
 * The running lifecycle operation of a workspace changed.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "WorkspaceOperationChanged".
 */
export interface WorkspaceOperationChanged {
  workspace_id: string;
  active_operation: WorkspaceOperation | null;
  intervention_required?: boolean;
  lifecycle_diagnostic?: string;
}
/**
 * New guest disk usage of a workspace.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "WorkspaceDiskUsageChanged".
 */
export interface WorkspaceDiskUsageChanged {
  workspace_id: string;
  disk_usage: WorkspaceDiskUsage;
}
/**
 * Guest filesystem usage of a workspace.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "WorkspaceDiskUsage".
 */
export interface WorkspaceDiskUsage {
  used_bytes: number;
  free_bytes: number;
  total_bytes: number;
  /**
   * ISO 8601 time of the sample.
   */
  observed_at: string;
}
/**
 * A workspace task failed; task_id is absent for recovery diagnostics.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "WorkspaceError".
 */
export interface WorkspaceError {
  workspace_id: string;
  task_id?: string;
  error: string;
}
/**
 * The runner of a workspace went online or offline.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "RunnerConnectivity".
 */
export interface RunnerConnectivity {
  workspace_id: string;
  runner_id: string;
}
/**
 * The version, update or setting of a runner the user manages changed; read the runner again.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "RunnerUpdateChanged".
 */
export interface RunnerUpdateChanged {
  runner_id: string;
}
/**
 * A background process changed its status.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "ProcessStatusChanged".
 */
export interface ProcessStatusChanged {
  workspace_id: string;
  process_id: string;
  status: ProcessStatus;
  exit_code: number | null;
  pid: number | null;
  log_path?: string;
  run_count?: number;
}
/**
 * A background process was removed.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "ProcessRemoved".
 */
export interface ProcessRemoved {
  workspace_id: string;
  process_id: string;
}
/**
 * A terminal of the user started. The connection that asked for it receives its output; any other one attaches first.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "TerminalStarted".
 */
export interface TerminalStarted {
  workspace_id: string;
  terminal_id: string;
  task_id: string;
  /**
   * Offset of the next output byte; missing for runners before 1.0.
   */
  position?: number;
}
/**
 * The connection receives the terminal's output from now on.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "TerminalAttached".
 */
export interface TerminalAttached {
  workspace_id: string;
  terminal_id: string;
  /**
   * Offset of the next output byte. Higher than the requested one when the output in between is lost.
   */
  position: number;
}
/**
 * Terminal output.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "TerminalOutput".
 */
export interface TerminalOutput {
  workspace_id: string;
  terminal_id: string;
  /**
   * Base64 encoded bytes.
   */
  data: string;
  /**
   * Offset of the first byte of data in the terminal's output; missing for runners before 1.0. Output may arrive again: skip what is known already, and attach again when bytes before it are missing.
   */
  position?: number;
}
/**
 * A terminal ended: idle, evicted, detached, closed or exited; unknown: it is gone or not the user's.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "TerminalClosed".
 */
export interface TerminalClosed {
  workspace_id: string;
  terminal_id: string;
  reason?: string;
}
/**
 * A terminal command was refused for now (the workspace is busy or its runner away).
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "TerminalError".
 */
export interface TerminalError {
  workspace_id?: string;
  terminal_id?: string;
  error: string;
  code: string;
}
/**
 * The desktop of a workspace runs; summaries never convey a client's own lease.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "DesktopStarted".
 */
export interface DesktopStarted {
  workspace_id: string;
  task_id?: string;
  proxy_url: string;
  computer_use_active: boolean;
  viewer_held: boolean;
  mcp_active: boolean;
  holder_count: number;
  generation?: number;
  epoch?: string;
}
/**
 * The desktop of a workspace stopped.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "DesktopStopped".
 */
export interface DesktopStopped {
  workspace_id: string;
  /**
   * Null when the desktop stopped without a viewer task.
   */
  task_id: string | null;
  generation?: number;
  epoch?: string;
}
/**
 * The viewer lease ended while computer use keeps the desktop.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "DesktopViewerReleased".
 */
export interface DesktopViewerReleased {
  workspace_id: string;
  task_id: string;
  computer_use_active: boolean;
  viewer_held: boolean;
  mcp_active: boolean;
  holder_count: number;
  generation?: number;
  epoch?: string;
}
/**
 * A user took the desktop input or gave it back; agents wait while a user controls it.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "DesktopControl".
 */
export interface DesktopControl {
  workspace_id: string;
  user_control: boolean;
}
/**
 * Directory listing; error and code are set when the request failed.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "FilesListResult".
 */
export interface FilesListResult {
  workspace_id: string;
  request_id: string;
  path: string;
  entries: FileEntry[];
  error?: string;
  code?: string;
}
/**
 * One directory entry.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "FileEntry".
 */
export interface FileEntry {
  name: string;
  path: string;
  type: "file" | "directory";
  size: number;
}
/**
 * File search result; error and code are set when the request failed.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "FilesFindResult".
 */
export interface FilesFindResult {
  workspace_id: string;
  request_id: string;
  query: string;
  paths: FoundFile[];
  truncated: boolean;
  error?: string;
  code?: string;
}
/**
 * A file search hit: workspace-absolute path and file name.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "FoundFile".
 */
export interface FoundFile {
  path: string;
  name: string;
}
/**
 * A streamed change of the current assistant message.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessPartUpdated".
 */
export interface HarnessPartUpdated {
  workspace_id: string;
  session_id: string;
  /**
   * Assistant message of the turn (routing key).
   */
  message_id: string;
  delta: HarnessPartDelta;
  step?: number;
  part_id?: string | null;
  part_position?: number;
  /**
   * Where the delta's text or reasoning starts in the part's output, in UTF-16 code units.
   */
  text_offset?: number;
}
/**
 * What changed in a part (one key per emit, plus title/call_id/state/display).
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessPartDelta".
 */
export interface HarnessPartDelta {
  text?: string;
  reasoning?: string;
  step_start?: number;
  step_finish?: number;
  cost?: number;
  tokens?: {
    [k: string]: number | undefined;
  };
  context?: {
    [k: string]: number | undefined;
  };
  tool_started?: string;
  tool_completed?: string;
  tool_error?: string;
  title?: string;
  call_id?: string;
  patch?: string;
  compaction?: boolean;
  steer?: string;
  steer_id?: string;
  skill_ids?: string[];
  /**
   * The clients' own ids of the messages this one stands for.
   */
  client_message_ids?: string[];
  state?: HarnessPartState;
  display?: HarnessPartDisplay;
  retry_scheduled?: number | null;
  retry_attempt?: number | null;
}
/**
 * Bounded, safe display projection of a part.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessPartDisplay".
 */
export interface HarnessPartDisplay {
  tool?: string;
  summary?: string;
  path?: string;
  preview?: HarnessDiffPreviewLine[];
  additions?: number;
  deletions?: number;
  question_rows?: HarnessQuestionPreviewRow[];
  subtask_id?: string;
  child_session_id?: string;
  agent?: string;
  status?: string;
  step?: number;
  auto?: boolean;
  overflow?: boolean;
  skill_ids?: string[];
  /**
   * The clients' own ids of the messages this one stands for.
   */
  client_message_ids?: string[];
  [k: string]:
    | JsonValue
    | string
    | HarnessDiffPreviewLine[]
    | number
    | HarnessQuestionPreviewRow[]
    | boolean
    | string[]
    | undefined;
}
/**
 * One line of a bounded diff preview.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessDiffPreviewLine".
 */
export interface HarnessDiffPreviewLine {
  type: "add" | "del" | "context";
  oldNo: number | null;
  newNo: number | null;
  content: string;
}
/**
 * A question with its answer in a part display.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessQuestionPreviewRow".
 */
export interface HarnessQuestionPreviewRow {
  header?: string;
  question: string;
  answer?: string;
  options?: HarnessQuestionOption[];
  multiple?: boolean;
}
/**
 * One answer option.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessQuestionOption".
 */
export interface HarnessQuestionOption {
  label: string;
  description?: string;
}
/**
 * Any JSON value.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "JsonValue".
 */
export interface JsonValue {
  [k: string]: unknown | undefined;
}
/**
 * A tool permission gate is waiting for the user.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessPermissionRequested".
 */
export interface HarnessPermissionRequested {
  workspace_id: string;
  session_id: string;
  root_session_id: string;
  request_id: string;
  tool: string;
  pattern: string;
  title: string;
  call_id: string;
  agent_name: string;
}
/**
 * A tool permission gate was decided.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessPermissionDecided".
 */
export interface HarnessPermissionDecided {
  workspace_id: string;
  session_id: string;
  root_session_id: string;
  request_id: string;
  decision: string;
  remember: string;
}
/**
 * A question gate is waiting for the user.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessQuestionAsked".
 */
export interface HarnessQuestionAsked {
  workspace_id: string;
  session_id: string;
  root_session_id: string;
  request_id: string;
  questions: HarnessQuestionItem[];
  call_id: string;
  status: "pending";
  agent_name: string;
}
/**
 * One question of a question gate.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessQuestionItem".
 */
export interface HarnessQuestionItem {
  header?: string;
  question: string;
  options?: HarnessQuestionOption[];
  multiple?: boolean;
}
/**
 * A question gate was answered, rejected or timed out.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessQuestionSettled".
 */
export interface HarnessQuestionSettled {
  workspace_id: string;
  session_id: string;
  root_session_id: string;
  request_id: string;
  status: "answered" | "rejected" | "timed_out";
}
/**
 * A session became busy or idle.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessSessionStatus".
 */
export interface HarnessSessionStatus {
  workspace_id: string;
  session_id: string;
  status: "busy" | "idle";
  message_id?: string;
  user_message_id?: string;
  model: string;
  reasoning_effort: string;
}
/**
 * New recap of a conversation.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessSessionSummary".
 */
export interface HarnessSessionSummary {
  workspace_id: string;
  session_id: string;
  summary: string;
}
/**
 * The conversation list of a workspace changed.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessConversationsChanged".
 */
export interface HarnessConversationsChanged {
  workspace_id: string;
}
/**
 * Full snapshot of the queued steers of a session.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessSteerQueue".
 */
export interface HarnessSteerQueue {
  workspace_id: string;
  session_id: string;
  steers: HarnessSteer[];
}
/**
 * A queued steering message.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessSteer".
 */
export interface HarnessSteer {
  id: string;
  content: string;
  skill_ids: string[];
  /**
   * The clients' own ids of the messages this one stands for.
   */
  client_message_ids: string[];
  created_at: string;
}
/**
 * Full snapshot of the scheduled messages of a session.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessScheduledMessages".
 */
export interface HarnessScheduledMessages {
  workspace_id: string;
  session_id: string;
  messages: HarnessScheduledMessage[];
}
/**
 * A message the server sends into its chat at send_at.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessScheduledMessage".
 */
export interface HarnessScheduledMessage {
  id: string;
  session_id: string;
  content: string;
  send_at: string;
  status: "pending" | "sending" | "failed";
  error: string;
  skill_ids: string[];
  /**
   * The clients' own ids of the messages this one stands for.
   */
  client_message_ids: string[];
  created_at: string;
}
/**
 * Full todo list of a session.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessTodoUpdated".
 */
export interface HarnessTodoUpdated {
  workspace_id: string;
  session_id: string;
  message_id: string;
  todos: HarnessTodo[];
  step?: number;
}
/**
 * One todo entry.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessTodo".
 */
export interface HarnessTodo {
  id: string;
  content: string;
  status: "pending" | "in_progress" | "completed" | "cancelled";
  priority: string;
  order: number;
}
/**
 * A subagent started.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessSubtaskStarted".
 */
export interface HarnessSubtaskStarted {
  workspace_id: string;
  session_id: string;
  message_id: string;
  subtask_id: string;
  agent: string;
  description: string;
  part_id: string;
  part_position?: number;
  child_session_id?: string;
  model?: string;
  reasoning_effort?: string;
}
/**
 * A subagent finished.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "HarnessSubtaskFinished".
 */
export interface HarnessSubtaskFinished {
  workspace_id: string;
  session_id: string;
  message_id: string;
  subtask_id: string;
  agent?: string;
  status: string;
  summary: string;
  child_session_id?: string;
}
/**
 * Events clients emit on the /frontend namespace; none takes an ack.
 */
export interface ClientEvents {
  "frontend:subscribe_workspace": WorkspaceSubscription;
  "frontend:unsubscribe_workspace": WorkspaceSubscription;
  "frontend:terminal_attach": TerminalAttach;
  "frontend:terminal_input": TerminalInput;
  "frontend:terminal_resize": TerminalResize;
  "frontend:terminal_close": TerminalClose;
  "frontend:files_list": FilesList;
  "frontend:files_find": FilesFind;
}
/**
 * Join or leave the event room of a workspace.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "WorkspaceSubscription".
 */
export interface WorkspaceSubscription {
  workspace_id: string;
}
/**
 * Go on with a terminal of the user, on a new connection or after a gap in its output. Answered by terminal:attached, terminal:closed (reason unknown: it is gone or not the user's) or terminal:error (not possible at the moment: try again).
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "TerminalAttach".
 */
export interface TerminalAttach {
  workspace_id: string;
  terminal_id: string;
  /**
   * Next output byte the client needs; null: everything still kept.
   */
  position?: number | null;
}
/**
 * Keyboard input for a terminal.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "TerminalInput".
 */
export interface TerminalInput {
  workspace_id: string;
  terminal_id: string;
  /**
   * Base64 encoded bytes.
   */
  data: string;
}
/**
 * Resize a terminal.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "TerminalResize".
 */
export interface TerminalResize {
  workspace_id: string;
  terminal_id: string;
  cols?: number;
  rows?: number;
}
/**
 * Close a terminal of the user.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "TerminalClose".
 */
export interface TerminalClose {
  workspace_id: string;
  terminal_id: string;
}
/**
 * List a workspace directory; answered by files:list_result.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "FilesList".
 */
export interface FilesList {
  workspace_id: string;
  request_id: string;
  path?: string;
}
/**
 * Search workspace file names; answered by files:find_result.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "FilesFind".
 */
export interface FilesFind {
  workspace_id: string;
  request_id: string;
  query: string;
  limit?: number;
}
/**
 * Aggregate desktop state clients may see (never an individual lease identity); part of desktop:started and desktop:viewer_released.
 *
 * This interface was referenced by `FrontendProtocol`'s JSON-Schema
 * via the `definition` "DesktopSummary".
 */
export interface DesktopSummary {
  viewer_held: boolean;
  mcp_active: boolean;
  holder_count: number;
  generation?: number;
  epoch?: string;
}

/** Every server to client event name of the catalogue. */
export const SERVER_EVENT_NAMES = [
  "server:restarting",
  "workspace:status_changed",
  "workspace:sharing_changed",
  "workspace:operation_changed",
  "workspace:disk_usage_changed",
  "workspace:error",
  "runner:online",
  "runner:offline",
  "runner:update_changed",
  "process:status_changed",
  "process:removed",
  "terminal:started",
  "terminal:attached",
  "terminal:output",
  "terminal:closed",
  "terminal:error",
  "desktop:started",
  "desktop:stopped",
  "desktop:viewer_released",
  "desktop:control",
  "files:list_result",
  "files:find_result",
  "harness.part_updated",
  "harness.permission_required",
  "harness.question_required",
  "harness.session_status",
  "harness.session_summary",
  "harness.conversations_changed",
  "harness.steer_queue",
  "harness.scheduled_messages",
  "harness.todo_updated",
  "harness.subtask_started",
  "harness.subtask_finished",
] as const satisfies readonly (keyof ServerEvents)[];

/** Every client to server event name of the catalogue. */
export const CLIENT_EVENT_NAMES = [
  "frontend:subscribe_workspace",
  "frontend:unsubscribe_workspace",
  "frontend:terminal_attach",
  "frontend:terminal_input",
  "frontend:terminal_resize",
  "frontend:terminal_close",
  "frontend:files_list",
  "frontend:files_find",
] as const satisfies readonly (keyof ClientEvents)[];
