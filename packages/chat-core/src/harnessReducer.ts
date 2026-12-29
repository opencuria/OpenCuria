/**
 * Reducers for harness streaming events (pure functions).
 *
 * The web and native stores delegate all `harness.part_updated` /
 * `todo_updated` / `subtask_started/finished` handling to these functions
 * so the block-model transitions are unit testable without sockets or REST.
 * Snapshot ordering and merging live in `harnessSnapshots`.
 *
 * Backend contract (coordinated with the harness service):
 * - every `harness.part_updated` / `subtask_started/finished` payload
 *   carries `message_id` (the current assistant shell) so live deltas
 *   route to the right turn;
 * - text/reasoning deltas additionally carry the persisted `part_id` of
 *   the running stream part;
 * - queued tools emit an initial `delta.tool_started` with `pending`
 *   state followed by the actual `delta.tool_started`
 *   with `running` state for the *same* `part_id`;
 * - `harness.session_status` busy/idle carries `message_id` of the
 *   current assistant (plus `user_message_id` for follow-up correlation);
 * - REST snapshots carry per-session `position` on messages and
 *   per-message `position` on parts.
 */
import type {
  HarnessMessage,
  HarnessPart,
  HarnessPartDelta,
  HarnessSubtaskFinishedEvent,
  HarnessSubtaskStartedEvent,
  HarnessTodo,
  HarnessTodoUpdatedEvent,
} from "./harness";
import { sortHarnessParts } from "./harnessSnapshots";
import { findLastItem } from "./lists";
import { appendPiece } from "./streamedOutput";

/** Route a live event to the assistant turn identified by the backend. */
export function routeAssistantMessage(
  messages: HarnessMessage[],
  sessionId: string,
  messageId: string,
): HarnessMessage {
  const existing = findAssistant(messages, messageId);
  if (existing) return existing;
  const created = assistantShell(sessionId, messageId);
  messages.push(created);
  return created;
}

/** Live events concern the latest turns, so the search starts at the end. */
export function findHarnessMessage(
  messages: readonly HarnessMessage[],
  messageId: string,
): HarnessMessage | undefined {
  return findLastItem(messages, (message) => message.id === messageId);
}

function findAssistant(
  messages: HarnessMessage[],
  messageId: string,
): HarnessMessage | undefined {
  const existing = findHarnessMessage(messages, messageId);
  return existing?.role === "assistant" ? existing : undefined;
}

/** An empty assistant turn the next deltas fill. */
function assistantShell(sessionId: string, messageId: string): HarnessMessage {
  return {
    id: messageId,
    session_id: sessionId,
    role: "assistant",
    content: "",
    parts: [],
    created_at: new Date().toISOString(),
  };
}

/**
 * Ensure the busy-anchored assistant shell exists for a
 * `harness.session_status: busy` event.
 *
 * Creates the server-id shell positioned after the anchoring user message
 * (optimistic follow-up) or at the end when the anchor is unknown, so the
 * fresh empty turn exists before the first delta arrives (Thinking shows
 * on the fresh turn, never a cursor on the previous answer).
 */
export function ensureBusyAssistant(
  messages: HarnessMessage[],
  sessionId: string,
  messageId: string,
  userMessageId?: string,
): HarnessMessage {
  const existing = findAssistant(messages, messageId);
  if (existing) return existing;
  const created = assistantShell(sessionId, messageId);
  if (userMessageId) {
    const anchor = messages.findIndex((m) => m.id === userMessageId);
    if (anchor !== -1) {
      messages.splice(anchor + 1, 0, created);
      return created;
    }
    // Optimistic follow-up user still local: anchor after the last user.
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      if (messages[i]?.role === "user") {
        messages.splice(i + 1, 0, created);
        return created;
      }
    }
  }
  messages.push(created);
  return created;
}

function findPart(
  message: HarnessMessage,
  partId: string,
): HarnessPart | undefined {
  return message.parts.find((part) => part.id === partId);
}

/** Queue entry id of a delivered `steer` part (`meta` live, `display` in timelines). */
function steerPartId(part: HarnessPart): string {
  if (part.type !== "steer") return "";
  const raw = part.meta?.["steer_id"] ?? part.display?.["steer_id"];
  return typeof raw === "string" ? raw : "";
}

/** The clients' own ids of the message a delivered `steer` part shows. */
export function steerMessageIds(part: HarnessPart): string[] {
  if (part.type !== "steer") return [];
  const ids =
    part.meta?.["client_message_ids"] ?? part.display?.client_message_ids;
  return Array.isArray(ids)
    ? ids.filter((id): id is string => typeof id === "string")
    : [];
}

/** True when any message of the session already holds the delivered steer. */
export function hasDeliveredSteer(
  messages: readonly HarnessMessage[],
  steerId: string,
): boolean {
  return messages.some((message) =>
    message.parts.some((part) => steerPartId(part) === steerId),
  );
}

/** Complete running text/reasoning streams so nothing merges across a boundary. */
function closeRunningStreams(
  message: HarnessMessage,
  except?: "text" | "reasoning",
): void {
  for (const part of message.parts) {
    if (part.state !== "running" && part.state !== "pending") continue;
    if (part.type === "text" && except !== "text") part.state = "completed";
    if (part.type === "reasoning" && except !== "reasoning")
      part.state = "completed";
  }
}

/** Routing of a delta; optional fields may be forwarded as undefined. */
export interface HarnessPartDeltaOptions {
  step?: number | undefined;
  partId?: string | null | undefined;
  partPosition?: number | undefined;
  /** Where the text or reasoning of the delta starts in the part's output. */
  textOffset?: number | undefined;
  messageId: string;
}

/**
 * Apply the same reducer to an immutable snapshot, sharing untouched rows.
 * Only the destination part and open text/reasoning streams can be mutated:
 * a delta may close those streams as it starts another kind of work. Nested
 * input/meta/display values are replaced by the reducer, never mutated.
 */
export function applyPartDeltaImmutable(
  messages: readonly HarnessMessage[],
  sessionId: string,
  delta: HarnessPartDelta,
  opts: HarnessPartDeltaOptions,
): HarnessMessage[] {
  const next = messages.map((message) => {
    if (
      message.id !== opts.messageId ||
      message.role !== "assistant" ||
      message.completed_at != null
    )
      return message;
    return {
      ...message,
      parts: message.parts.map((part) =>
        part.id === opts.partId ||
        ((part.type === "text" || part.type === "reasoning") &&
          (part.state === "running" || part.state === "pending"))
          ? { ...part }
          : part,
      ),
    };
  });
  applyPartDelta(next, sessionId, delta, opts);
  return next;
}

/**
 * Apply a `harness.part_updated` delta to its per-turn assistant message.
 *
 * Routing is deterministic on `opts.messageId` (backend `message_id`):
 * a fresh id creates a new server-id shell instead of appending to the
 * previous answer, and late events for an older id route to that old turn
 * (completed turns ignore further deltas so stale events can never attach
 * to the latest turn). Parts are identified by persisted `part_id`;
 * tool starts carry explicit pending/running states, and completions carry
 * compact display projections. Full tool details load through REST.
 * `step_start`/`step_finish` create step marker parts.
 */
export function applyPartDelta(
  messages: HarnessMessage[],
  sessionId: string,
  delta: HarnessPartDelta,
  opts: HarnessPartDeltaOptions,
): HarnessMessage {
  const message = routeAssistantMessage(messages, sessionId, opts.messageId);
  // Completed turns are frozen: late/stale duplicates for an older
  // message_id must not resurrect them nor leak into the latest turn.
  if (message.completed_at != null || !opts.partId) return message;
  const target: DeltaTarget = {
    message,
    sessionId,
    partId: opts.partId,
    delta,
    step: opts.step,
    textOffset: opts.textOffset,
  };
  const initialPartCount = message.parts.length;
  for (const apply of DELTA_APPLIERS) apply(target);
  const positionChanged = applyPartPosition(target, opts.partPosition);
  // Text deltas mutate their existing part in place. Sorting/replacing the
  // array on every chunk needlessly invalidates consumers that derive maps
  // from part membership and IDs.
  if (message.parts.length !== initialPartCount || positionChanged) {
    const sortedParts = sortHarnessParts(message.parts);
    if (sortedParts.some((part, index) => part !== message.parts[index])) {
      message.parts = sortedParts;
    }
  }
  return message;
}

/** The turn and part a delta applies to. */
interface DeltaTarget {
  message: HarnessMessage;
  sessionId: string;
  partId: string;
  delta: HarnessPartDelta;
  step: number | undefined;
  textOffset: number | undefined;
}

/** The fields every part of a delta's target has. */
type PartFields = Omit<HarnessPart, "id" | "message_id" | "session_id">;

/** A new part of the target turn. */
function addPart(target: DeltaTarget, fields: PartFields): HarnessPart {
  const part: HarnessPart = {
    id: target.partId,
    message_id: target.message.id,
    session_id: target.sessionId,
    ...fields,
  };
  target.message.parts.push(part);
  return part;
}

/** The target part, created from `fields` when the turn lacks it. */
function targetPart(target: DeltaTarget, fields: PartFields): HarnessPart {
  return findPart(target.message, target.partId) ?? addPart(target, fields);
}

/** `{ step }` when the delta belongs to a numbered step. */
function stepMeta(step: number | undefined): Record<string, unknown> {
  return step !== undefined ? { step } : {};
}

/** A text or reasoning chunk extends its running stream part by `added`. */
function appendStream(
  target: DeltaTarget,
  type: "text" | "reasoning",
  chunk: string,
): { part: HarnessPart; added: string } {
  closeRunningStreams(target.message, type);
  const part = targetPart(target, {
    type,
    state: "running",
    title: "",
    output: "",
  });
  part.state = "running";
  return { part, added: appendPiece(part, chunk, target.textOffset) };
}

function applyText(target: DeltaTarget): void {
  const { text } = target.delta;
  if (!text) return;
  target.message.content += appendStream(target, "text", text).added;
}

function applyReasoning(target: DeltaTarget): void {
  const { reasoning } = target.delta;
  if (!reasoning) return;
  const { part } = appendStream(target, "reasoning", reasoning);
  if (target.step !== undefined)
    part.meta = { ...part.meta, step: target.step };
}

function applyToolStarted(target: DeltaTarget): void {
  const { delta, step } = target;
  const tool = delta.tool_started;
  if (!tool || (delta.state !== "pending" && delta.state !== "running")) return;
  closeRunningStreams(target.message);
  const existing = findPart(target.message, target.partId);
  if (!existing) {
    addPart(target, {
      type: "tool",
      state: delta.state,
      ...(delta.call_id === undefined ? {} : { call_id: delta.call_id }),
      tool,
      title: delta.title ?? tool,
      input: { tool },
      output: "",
      meta: stepMeta(step),
      detail_loaded: false,
    });
    return;
  }
  existing.tool = tool;
  existing.title = delta.title ?? existing.title;
  if (delta.call_id !== undefined) existing.call_id = delta.call_id;
  existing.input = { ...existing.input, tool };
  if (step !== undefined) existing.meta = { ...existing.meta, step };
  existing.state = delta.state;
}

function applyToolFinished(target: DeltaTarget): void {
  const { delta } = target;
  if (!delta.tool_completed && !delta.tool_error) return;
  closeRunningStreams(target.message);
  const part = targetPart(target, {
    type: "tool",
    state: "pending",
    title: "",
    output: "",
    meta: stepMeta(target.step),
    detail_loaded: false,
  });
  finishToolPart(part, delta);
}

/** A tool's outcome: final state, names from the display, error output. */
function finishToolPart(part: HarnessPart, delta: HarnessPartDelta): void {
  part.state = delta.tool_error ? "error" : "completed";
  nameToolPart(part, delta);
  if (delta.call_id !== undefined) part.call_id = delta.call_id;
  if (delta.display) part.display = delta.display;
  if (delta.tool_error && !part.detail_loaded) part.output = delta.tool_error;
}

/** Tool name and title from the delta or its display, kept when absent. */
function nameToolPart(part: HarnessPart, delta: HarnessPartDelta): void {
  if (delta.tool_completed) part.tool = delta.tool_completed;
  else if (delta.display?.tool) part.tool = delta.display.tool;
  part.title = delta.title ?? delta.display?.summary ?? part.title;
  part.input = { ...part.input, ...(part.tool ? { tool: part.tool } : {}) };
}

function applyStepStart(target: DeltaTarget): void {
  const step = target.delta.step_start;
  if (step === undefined) return;
  closeRunningStreams(target.message);
  const part = targetPart(target, {
    type: "step-start",
    state: "running",
    title: "",
    output: "",
  });
  part.type = "step-start";
  part.state = "running";
  part.title = `Step ${String(step)}`;
  part.meta = { ...part.meta, step };
}

/** Context usage reported before the step finishes lands on its marker. */
function applyContext(target: DeltaTarget): void {
  const { context, step_finish } = target.delta;
  if (!context || step_finish !== undefined) return;
  const part = targetPart(target, {
    type: "step-start",
    state: "running",
    title: `Step ${String(target.step ?? 1)}`,
    output: "",
    meta: { step: target.step },
  });
  part.meta = { ...part.meta, context };
}

function applyStepFinish(target: DeltaTarget): void {
  const { delta } = target;
  const step = delta.step_finish;
  if (step === undefined) return;
  closeRunningStreams(target.message);
  // Usage meta forwarded on step-finish parts.
  const usage = {
    cost: delta.cost,
    tokens: delta.tokens,
    context: delta.context,
  };
  addPart(target, {
    type: "step-finish",
    state: "completed",
    title: `Step ${String(step)} finished`,
    output: "",
    meta: {
      step,
      ...Object.fromEntries(
        Object.entries(usage).filter(([, value]) => value !== undefined),
      ),
    },
  });
}

function applyPatch(target: DeltaTarget): void {
  const { patch, display } = target.delta;
  if (patch === undefined) return;
  closeRunningStreams(target.message);
  const existing = findPart(target.message, target.partId);
  if (!existing) {
    addPart(target, {
      type: "patch",
      state: "completed",
      title: patch || "Patch",
      output: "",
      // The bounded preview renders the card; the full diff loads on expand.
      ...(display === undefined ? {} : { display }),
      detail_loaded: false,
      meta: stepMeta(target.step),
    });
    return;
  }
  existing.type = "patch";
  existing.state = "completed";
  if (patch) existing.title = patch;
  if (display === undefined) delete existing.display;
  else existing.display = display;
  existing.detail_loaded = false;
}

function applyCompaction(target: DeltaTarget): void {
  if (target.delta.compaction === undefined) return;
  closeRunningStreams(target.message);
  const part = targetPart(target, {
    type: "compaction",
    state: "completed",
    title: "Session compacted",
    output: "",
    meta: {},
  });
  part.type = "compaction";
  part.state = "completed";
}

/** What a steer part keeps of its queue entry: its ids and the skills sent with it. */
function steerMeta(delta: HarnessPartDelta): Record<string, unknown> {
  return {
    ...(delta.steer_id ? { steer_id: delta.steer_id } : {}),
    ...(delta.client_message_ids?.length
      ? { client_message_ids: delta.client_message_ids }
      : {}),
    ...(delta.skill_ids?.length ? { skill_ids: delta.skill_ids } : {}),
  };
}

/**
 * A user message injected into the running turn. The stream continues in a
 * NEW text part afterwards, so open text/reasoning streams close first.
 * Idempotent: a replayed event or a REST snapshot may already hold it.
 */
function applySteer(target: DeltaTarget): void {
  const { steer } = target.delta;
  if (steer === undefined) return;
  closeRunningStreams(target.message);
  const meta = steerMeta(target.delta);
  const existing = findPart(target.message, target.partId);
  if (!existing) {
    addPart(target, {
      type: "steer",
      state: "completed",
      title: "",
      output: steer,
      meta,
    });
    return;
  }
  existing.type = "steer";
  existing.state = "completed";
  if (!existing.output) existing.output = steer;
  existing.meta = { ...existing.meta, ...meta };
}

/** Delta kinds in the order one delta applies them. */
const DELTA_APPLIERS: readonly ((target: DeltaTarget) => void)[] = [
  applyText,
  applyReasoning,
  applyToolStarted,
  applyToolFinished,
  applyStepStart,
  applyContext,
  applyStepFinish,
  applyPatch,
  applyCompaction,
  applySteer,
];

/**
 * The server assigns a position when the part is created. REST fetches may
 * race later socket events; applying that position to the live row keeps
 * newly merged snapshots in the same chronological order.
 */
function applyPartPosition(
  target: DeltaTarget,
  position: number | undefined,
): boolean {
  if (position === undefined) return false;
  const part = findPart(target.message, target.partId);
  if (!part || part.position === position) return false;
  part.position = position;
  return true;
}

/** Replace the todo list for a session (`harness.todo_updated`). */
export function applyTodoUpdate(
  event: Pick<HarnessTodoUpdatedEvent, "todos">,
): HarnessTodo[] {
  return [...event.todos];
}

/** Create a running subtask part (`harness.subtask_started`). */
export function applySubtaskStarted(
  message: HarnessMessage,
  sessionId: string,
  event: HarnessSubtaskStartedEvent,
): HarnessPart {
  const existing = findPart(message, event.part_id);
  if (existing) {
    existing.state = "running";
    if (event.part_position !== undefined)
      existing.position = event.part_position;
    return existing;
  }
  closeRunningStreams(message);
  const part: HarnessPart = {
    id: event.part_id,
    message_id: message.id,
    session_id: sessionId,
    ...(event.part_position === undefined
      ? {}
      : { position: event.part_position }),
    type: "subtask",
    state: "running",
    title: event.description || `Subagent ${event.agent}`,
    output: "",
    meta: {
      subtask_id: event.subtask_id,
      agent: event.agent,
      ...(event.child_session_id
        ? { child_session_id: event.child_session_id }
        : {}),
      ...(event.model ? { model: event.model } : {}),
      ...(event.reasoning_effort
        ? { reasoning_effort: event.reasoning_effort }
        : {}),
    },
  };
  message.parts.push(part);
  return part;
}

/** Transition a subtask part to completed/error (`harness.subtask_finished`). */
export function applySubtaskFinished(
  message: HarnessMessage,
  event: HarnessSubtaskFinishedEvent,
): HarnessPart | undefined {
  const part = message.parts.find(
    (part) =>
      part.type === "subtask" && part.meta?.["subtask_id"] === event.subtask_id,
  );
  if (!part) return undefined;
  part.state = event.status === "completed" ? "completed" : "error";
  part.meta = {
    ...part.meta,
    subtask_id: event.subtask_id,
    status: event.status,
    ...(event.child_session_id
      ? { child_session_id: event.child_session_id }
      : {}),
  };
  if (event.summary) part.output = event.summary;
  return part;
}
