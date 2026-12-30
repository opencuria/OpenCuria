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
import type * as Realtime from "./generated/realtimeFrontend";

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
export type HarnessPartState = Realtime.HarnessPartState;

/** Lightweight timeline projection of a part (realtime contract). */
type HarnessPartDisplay = Realtime.HarnessPartDisplay;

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
  /**
   * Text of a stream that never arrived: `length` characters in all, the last
   * of them right before `output[at]`. The next snapshot fills it in.
   */
  missed?: { at: number; length: number };
  meta?: Record<string, unknown>;
  /** Lightweight timeline projection used before detail is requested. */
  display?: HarnessPartDisplay;
  /** False when heavy fields are intentionally omitted from the timeline. */
  detail_loaded?: boolean;
  /** Per-message chronological order (0-based, gap-tolerant). */
  position?: number;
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
  /** The clients' own ids of the messages this prompt stands for. */
  client_message_ids?: string[];
  cost?: number;
  tokens?: Record<string, number>;
  finish?: string;
  error?: string;
  /**
   * ISO timestamp when the provider account whose limit ended the turn is
   * available again; null when nobody knows.
   */
  retry_at?: string | null;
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

/** One entry of a session's todo list (REST and realtime contracts agree). */
export type HarnessTodo = Realtime.HarnessTodo;

/** One persistent todo entry of a harness session. */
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

type HarnessQuestionItem = Realtime.HarnessQuestionItem;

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

/**
 * The body of a user turn: the prompt and only the run options given. With an
 * id of its own (`UnsentMessages`) it may be sent repeatedly.
 */
export function harnessMessageIn(
  prompt: string,
  options: HarnessTurnOptions,
  clientMessageId?: string,
): HarnessMessageIn {
  const { mode, model, reasoningEffort, skillIds } = options;
  return {
    prompt,
    ...(clientMessageId === undefined
      ? {}
      : { client_message_id: clientMessageId }),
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

/** A message into the running turn, with the skills chosen for it. */
export type HarnessSteerIn = Schemas["HarnessSteerIn"];

/**
 * A user message sent while the agent runs ("steering"). Queued entries are
 * delivered into the running turn at the next step boundary; delivered ones
 * become a `steer` part inside the assistant message.
 */
export type HarnessSteer = Realtime.HarnessSteer;

/**
 * A user message the server sends into its chat at `send_at`: a new turn
 * while the agent is idle, a steer of the running turn otherwise. A failed
 * message keeps its text and `error` until the user retries or edits it.
 */
export type HarnessScheduledMessage = Realtime.HarnessScheduledMessage;

/** Org-wide harness conversation row for the dashboard feed. */
/** One chat of the conversation list (`GET /harness/conversations/`). */
export type HarnessConversation = Schemas["HarnessConversationOut"];

// --- Socket event payloads (generated realtime contract) -------------------

/** What changed in a part (`harness.part_updated`, one key per emit). */
export type HarnessPartDelta = Realtime.HarnessPartDelta;

export type HarnessPartUpdatedEvent = Realtime.HarnessPartUpdated;

/** A permission gate opened (no `decision`) or was decided. */
export type HarnessPermissionRequiredEvent = Realtime.HarnessPermissionRequired;

/** A question gate opened (`status: "pending"`) or settled. */
export type HarnessQuestionRequiredEvent = Realtime.HarnessQuestionRequired;

export type HarnessSessionStatusEvent = Realtime.HarnessSessionStatus;

/** Full snapshot of the queued (not yet delivered) steers of a session. */
export type HarnessSteerQueueEvent = Realtime.HarnessSteerQueue;

/** Full snapshot of the scheduled (not yet delivered) messages of a session. */
export type HarnessScheduledMessagesEvent = Realtime.HarnessScheduledMessages;

export type HarnessTodoUpdatedEvent = Realtime.HarnessTodoUpdated;

export type HarnessSubtaskStartedEvent = Realtime.HarnessSubtaskStarted;

export type HarnessSubtaskFinishedEvent = Realtime.HarnessSubtaskFinished;
