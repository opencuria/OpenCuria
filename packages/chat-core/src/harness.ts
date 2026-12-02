/**
 * Harness block-model types for the frontend chat.
 *
 * Mirrors `backend/apps/harness/models.py` (HarnessSession, HarnessMessage,
 * HarnessPart, Todo, PermissionRequest) and the frontend socket payloads
 * emitted by `HarnessService` (`harness.part_updated`,
 * `harness.permission_required`, `harness.session_status`,
 * `harness.session_summary`, `harness.todo_updated`,
 * `harness.subtask_started/finished`).
 */

import type { components } from "./generated/openapi";

type Schemas = components["schemas"];

// --- Block model -----------------------------------------------------------

/** Persisted part types (`HarnessPartType` in the backend). */
export type HarnessPartType =
  | "text"
  | "reasoning"
  | "tool"
  | "step-start"
  | "step-finish"
  | "subtask"
  | "patch"
  | "compaction"
  | "steer";

/** Lifecycle states of a part (`HarnessPartState` in the backend). */
export type HarnessPartState = "pending" | "running" | "completed" | "error";

/** One streamed block (text/tool/step/subtask) of an assistant message. */
export interface HarnessPart {
  id: string;
  message_id?: string;
  session_id: string;
  type: HarnessPartType;
  state: HarnessPartState;
  call_id?: string;
  /** Tool name for tool parts (kept in `input.tool` by the backend). */
  tool?: string;
  title: string;
  input?: Record<string, unknown>;
  output: string;
  meta?: Record<string, unknown>;
  /** Lightweight timeline projection used before detail is requested. */
  display?: HarnessPartDisplay;
  /** False when heavy fields are intentionally omitted from the timeline. */
  detail_loaded?: boolean;
  /** Per-message chronological order (0-based, gap-tolerant). */
  position?: number;
}

interface HarnessDiffPreviewLine {
  type: "add" | "del" | "context";
  oldNo: number | null;
  newNo: number | null;
  content: string;
}

interface HarnessQuestionPreviewRow {
  header?: string;
  question: string;
  answer?: string;
  options?: { label: string; description?: string }[];
  multiple?: boolean;
}

/** Safe bounded summary fields supplied by the lightweight timeline API. */
interface HarnessPartDisplay {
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
  [key: string]: unknown;
}

/** One user prompt or assistant answer inside a harness session. */
export interface HarnessMessage {
  id: string;
  session_id: string;
  harness_id?: HarnessId;
  role: "user" | "assistant";
  content: string;
  model?: string;
  reasoning_effort?: string;
  /** Skill UUIDs active for this user turn (persisted per message). */
  skill_ids?: string[];
  cost?: number;
  tokens?: Record<string, number>;
  finish?: string;
  error?: string;
  /** ISO timestamp when the user dismissed the stopped/failed notice. */
  notice_dismissed_at?: string | null;
  parts: HarnessPart[];
  /** Per-session chronological order (0-based, gap-tolerant). */
  position?: number;
  /** Alias for `position` on REST snapshots (backend `message_position`). */
  message_position?: number;
  created_at?: string;
  completed_at?: string | null;
  /**
   * Client-only render identity of a prompt sent from this client: the
   * server's copy inherits it from the optimistic row it replaces.
   */
  client_key?: string;
}

/** Harness engine selected for a conversation. */
export type HarnessId = Schemas["HarnessSessionOut"]["harness_id"];

/** Execution mode of a harness session. */
export type HarnessSessionMode = Schemas["HarnessSessionMode"];

/** Lifecycle state of a harness session. */
export type HarnessSessionStatus = Schemas["HarnessSessionStatus"];

/** Pending user-gate kind on a conversation (permission / question). */
export type HarnessAttentionKind =
  Schemas["HarnessSessionOut"]["attention_kind"];

/** One persistent agent conversation bound to a workspace. */
/** A chat session as the REST API returns it. */
export type HarnessSession = Schemas["HarnessSessionOut"];

/** One persistent todo entry of a harness session. */
export interface HarnessTodo {
  id: string;
  content: string;
  status: "pending" | "in_progress" | "completed" | "cancelled";
  priority: string;
  order: number;
}

/** A pending tool-permission gate surfaced to the user. */
export interface HarnessPermissionRequest {
  request_id: string;
  session_id: string;
  workspace_id: string;
  tool: string;
  /** The matched action/pattern preview (e.g. the shell command). */
  pattern: string;
  title: string;
  call_id?: string;
  status?: "pending" | "approved" | "rejected";
  /** Agent that issued the gate (child subagents include explore/general/…). */
  agent_name?: string;
}

/** Permission resolution choice (`HarnessPermissionResolveIn`). */
export type HarnessPermissionResponse = "once" | "always" | "reject";

interface HarnessQuestionOption {
  label: string;
  description?: string;
}

interface HarnessQuestionItem {
  header?: string;
  question: string;
  options?: HarnessQuestionOption[];
  multiple?: boolean;
}

/** A pending question gate surfaced to the user mid-run. */
export interface HarnessQuestionRequest {
  request_id: string;
  session_id: string;
  workspace_id: string;
  questions: HarnessQuestionItem[];
  call_id?: string;
  status?: "pending" | "answered" | "rejected" | "timed_out";
  /** Agent that issued the gate (child subagents include explore/general/…). */
  agent_name?: string;
}

// --- REST payloads -----------------------------------------------------------

export type HarnessSessionCreateIn = Schemas["HarnessSessionCreateIn"];

export type HarnessSessionPatchIn = Schemas["HarnessSessionPatchIn"];

export type HarnessMessageIn = Schemas["HarnessMessageIn"];

/** Run options of a user turn; an absent option keeps the session's value. */
export interface HarnessTurnOptions {
  mode?: HarnessSessionMode | undefined;
  model?: string | undefined;
  reasoningEffort?: string | undefined;
  skillIds?: string[] | undefined;
}

/** The body of a user turn: the prompt and only the run options given. */
export function harnessMessageIn(
  prompt: string,
  options: HarnessTurnOptions,
): HarnessMessageIn {
  const { mode, model, reasoningEffort, skillIds } = options;
  return {
    prompt,
    ...(mode === undefined ? {} : { mode }),
    ...(model === undefined ? {} : { model }),
    ...(reasoningEffort === undefined
      ? {}
      : { reasoning_effort: reasoningEffort }),
    ...(skillIds === undefined ? {} : { skill_ids: skillIds }),
  };
}

/** Schedule payload. Run options apply when the message starts a new turn. */
export type HarnessScheduledMessageIn = Schemas["HarnessScheduledMessageIn"];

/** Fork payload. Omit message_id for full-session fork. */
export type HarnessForkIn = Schemas["HarnessForkIn"];

/** Edit payload: rerun from a user message. */
export type HarnessMessageEditIn = Schemas["HarnessMessageEditIn"];

/**
 * A user message sent while the agent runs ("steering"). Queued entries are
 * delivered into the running turn at the next step boundary; delivered ones
 * become a `steer` part inside the assistant message.
 */
export interface HarnessSteer {
  id: string;
  content: string;
  created_at: string;
}

/** Delivery state of a scheduled message; delivered ones disappear. */
type HarnessScheduledMessageStatus = "pending" | "sending" | "failed";

/**
 * A user message the server sends into its chat at `send_at`: a new turn
 * while the agent is idle, a steer of the running turn otherwise. A failed
 * message keeps its text and `error` until the user retries or edits it.
 */
export interface HarnessScheduledMessage {
  id: string;
  session_id: string;
  content: string;
  /** ISO timestamp of the delivery. */
  send_at: string;
  status: HarnessScheduledMessageStatus;
  error?: string;
  /** Skills applied when the message starts a new turn. */
  skill_ids?: string[];
  created_at: string;
}

/** Org-wide harness conversation row for the dashboard feed. */
/** One chat of the conversation list (`GET /harness/conversations/`). */
export type HarnessConversation = Schemas["HarnessConversationOut"];

// --- Socket event payloads ---------------------------------------------------

/** Delta map inside `harness.part_updated` (exactly one key per emit). */
export interface HarnessPartDelta {
  text?: string;
  reasoning?: string;
  step_start?: number;
  step_finish?: number;
  cost?: number;
  tokens?: Record<string, number>;
  /** Current context occupancy and effective limit reported by the runtime. */
  context?: Record<string, number>;
  tool_started?: string;
  tool_completed?: string;
  tool_error?: string;
  title?: string;
  call_id?: string;
  patch?: string;
  compaction?: boolean;
  /** Delivered steer text (a user message injected into the running turn). */
  steer?: string;
  /** Id of the delivered queue entry (`meta.steer_id` on the `steer` part). */
  steer_id?: string;
  /** Explicit tool lifecycle state supplied by the backend. */
  state?: HarnessPartState;
  /** Bounded, safe compact display projection for completed/error parts. */
  display?: HarnessPartDisplay;
}

export interface HarnessPartUpdatedEvent {
  workspace_id: string;
  session_id: string;
  /** Backend assistant shell id — the deterministic per-turn routing key. */
  message_id: string;
  delta: HarnessPartDelta;
  step?: number;
  /** Absent on notices without a persisted part (for example provider retries). */
  part_id?: string | null;
  part_position?: number;
}

export interface HarnessPermissionRequiredEvent {
  workspace_id: string;
  session_id: string;
  root_session_id?: string;
  request_id?: string;
  tool: string;
  pattern: string;
  title: string;
  call_id?: string;
  decision?: string;
  remember?: string;
  agent_name?: string;
}

export interface HarnessPermissionResolvedEvent {
  workspace_id: string;
  session_id: string;
  root_session_id?: string;
  request_id: string;
  decision: string;
  remember: string;
}

export interface HarnessQuestionRequiredEvent {
  workspace_id: string;
  session_id: string;
  root_session_id?: string;
  request_id: string;
  questions: HarnessQuestionItem[];
  call_id?: string;
  status?: string;
  agent_name?: string;
}

export interface HarnessQuestionResolvedEvent {
  workspace_id: string;
  session_id: string;
  root_session_id?: string;
  request_id: string;
  status: string;
}

export interface HarnessSessionStatusEvent {
  workspace_id: string;
  session_id: string;
  status: HarnessSessionStatus;
  /** Backend assistant shell id for this run (per-turn routing anchor). */
  message_id?: string;
  /** User message id that opened this run (follow-up correlation). */
  user_message_id?: string;
  model?: string;
  reasoning_effort?: string;
}

export interface HarnessSessionSummaryEvent {
  workspace_id: string;
  session_id: string;
  summary: string;
}

/** Full snapshot of the queued (not yet delivered) steers of a session. */
export interface HarnessSteerQueueEvent {
  workspace_id: string;
  session_id: string;
  steers: HarnessSteer[];
}

/** Full snapshot of the scheduled (not yet delivered) messages of a session. */
export interface HarnessScheduledMessagesEvent {
  workspace_id: string;
  session_id: string;
  messages: HarnessScheduledMessage[];
}

export interface HarnessTodoUpdatedEvent {
  workspace_id: string;
  session_id: string;
  todos: HarnessTodo[];
  step?: number;
}

export interface HarnessSubtaskStartedEvent {
  workspace_id: string;
  session_id: string;
  /** Backend assistant shell id — routes to the right turn. */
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

export interface HarnessSubtaskFinishedEvent {
  workspace_id: string;
  session_id: string;
  /** Backend assistant shell id — routes to the right turn. */
  message_id: string;
  subtask_id: string;
  agent?: string;
  status: string;
  summary: string;
  child_session_id?: string;
}
