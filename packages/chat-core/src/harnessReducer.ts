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

/** Route a live event to the assistant turn identified by the backend. */
export function routeAssistantMessage(
  messages: HarnessMessage[],
  sessionId: string,
  messageId: string,
): HarnessMessage {
  const existing = messages.find((message) => message.id === messageId);
  if (existing?.role === "assistant") return existing;
  const created: HarnessMessage = {
    id: messageId,
    session_id: sessionId,
    role: "assistant",
    content: "",
    parts: [],
    created_at: new Date().toISOString(),
  };
  messages.push(created);
  return created;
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
  const existing = messages.find((m) => m.id === messageId);
  if (existing && existing.role === "assistant") return existing;
  const created: HarnessMessage = {
    id: messageId,
    session_id: sessionId,
    role: "assistant",
    content: "",
    parts: [],
    created_at: new Date().toISOString(),
  };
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

/**
 * Queue entry id of a delivered `steer` part (`meta` live, `display` in timelines).
 * @internal Exported for its tests.
 */
export function steerPartId(part: HarnessPart): string {
  if (part.type !== "steer") return "";
  const raw = part.meta?.["steer_id"] ?? part.display?.["steer_id"];
  return typeof raw === "string" ? raw : "";
}

/** True when any message of the session already holds the delivered steer. */
export function hasDeliveredSteer(
  messages: HarnessMessage[],
  steerId: string,
): boolean {
  return messages.some((message) =>
    message.parts.some((part) => steerPartId(part) === steerId),
  );
}

function ensureStreamPart(
  message: HarnessMessage,
  sessionId: string,
  partId: string,
  type: "text" | "reasoning",
  step?: number,
): HarnessPart {
  let part = findPart(message, partId);
  if (!part) {
    part = {
      id: partId,
      message_id: message.id,
      session_id: sessionId,
      type,
      state: "running",
      title: "",
      output: "",
    };
    message.parts.push(part);
  }
  if (step !== undefined) part.meta = { ...part.meta, step };
  return part;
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

/** Usage meta keys forwarded on step-finish parts. */
const STEP_FINISH_META_KEYS = ["cost", "tokens", "step", "context"] as const;

export interface HarnessPartDeltaOptions {
  step?: number;
  partId?: string | null;
  partPosition?: number;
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
  const partId = opts.partId;

  const initialPartCount = message.parts.length;
  let partPositionChanged = false;

  if (delta.text) {
    closeRunningStreams(message, "text");
    const part = ensureStreamPart(message, sessionId, partId, "text");
    part.state = "running";
    part.output += delta.text;
    message.content += delta.text;
  }

  if (delta.reasoning) {
    closeRunningStreams(message, "reasoning");
    const part = ensureStreamPart(
      message,
      sessionId,
      partId,
      "reasoning",
      opts.step,
    );
    part.state = "running";
    part.output += delta.reasoning;
  }

  if (
    delta.tool_started &&
    (delta.state === "pending" || delta.state === "running")
  ) {
    closeRunningStreams(message);
    const existing = findPart(message, partId);
    if (existing) {
      existing.tool = delta.tool_started;
      existing.title = delta.title ?? existing.title;
      existing.call_id = delta.call_id ?? existing.call_id;
      existing.input = { ...existing.input, tool: delta.tool_started };
      if (opts.step !== undefined)
        existing.meta = { ...existing.meta, step: opts.step };
      existing.state = delta.state;
    } else {
      message.parts.push({
        id: partId,
        message_id: message.id,
        session_id: sessionId,
        type: "tool",
        state: delta.state,
        ...(delta.call_id === undefined ? {} : { call_id: delta.call_id }),
        tool: delta.tool_started,
        title: delta.title ?? delta.tool_started,
        input: { tool: delta.tool_started },
        output: "",
        meta: opts.step !== undefined ? { step: opts.step } : {},
        detail_loaded: false,
      });
    }
  }

  if (delta.tool_completed || delta.tool_error) {
    closeRunningStreams(message);
    let part = findPart(message, partId);
    if (!part) {
      part = {
        id: partId,
        message_id: message.id,
        session_id: sessionId,
        type: "tool",
        state: "pending",
        title: "",
        output: "",
        meta: opts.step !== undefined ? { step: opts.step } : {},
        detail_loaded: false,
      };
      message.parts.push(part);
    }
    part.state = delta.tool_error ? "error" : "completed";
    part.tool = delta.tool_completed || delta.display?.tool || part.tool;
    part.title = delta.title ?? delta.display?.summary ?? part.title;
    part.call_id = delta.call_id ?? part.call_id;
    part.input = { ...part.input, ...(part.tool ? { tool: part.tool } : {}) };
    if (delta.display) part.display = delta.display;
    if (delta.tool_error && !part.detail_loaded) part.output = delta.tool_error;
  }

  if (delta.step_start !== undefined) {
    closeRunningStreams(message);
    const existing = findPart(message, partId);
    if (existing) {
      existing.type = "step-start";
      existing.state = "running";
      existing.title = `Step ${delta.step_start}`;
      existing.meta = { ...existing.meta, step: delta.step_start };
    } else {
      message.parts.push({
        id: partId,
        message_id: message.id,
        session_id: sessionId,
        type: "step-start",
        state: "running",
        title: `Step ${delta.step_start}`,
        output: "",
        meta: { step: delta.step_start },
      });
    }
  }

  if (delta.context && delta.step_finish === undefined) {
    let part = findPart(message, partId);
    if (!part) {
      part = {
        id: partId,
        message_id: message.id,
        session_id: sessionId,
        type: "step-start",
        state: "running",
        title: `Step ${opts.step ?? 1}`,
        output: "",
        meta: { step: opts.step },
      };
      message.parts.push(part);
    }
    part.meta = { ...part.meta, context: delta.context };
  }

  if (delta.step_finish !== undefined) {
    closeRunningStreams(message);
    const meta: Record<string, unknown> = { step: delta.step_finish };
    for (const key of STEP_FINISH_META_KEYS) {
      const value = (delta as Record<string, unknown>)[key];
      if (value !== undefined) meta[key] = value;
    }
    message.parts.push({
      id: partId,
      message_id: message.id,
      session_id: sessionId,
      type: "step-finish",
      state: "completed",
      title: `Step ${delta.step_finish} finished`,
      output: "",
      meta,
    });
  }

  if (delta.patch !== undefined) {
    closeRunningStreams(message);
    const existing = findPart(message, partId);
    if (existing) {
      existing.type = "patch";
      existing.state = "completed";
      if (delta.patch) existing.title = delta.patch;
      existing.display = delta.display;
      existing.detail_loaded = false;
    } else {
      message.parts.push({
        id: partId,
        message_id: message.id,
        session_id: sessionId,
        type: "patch",
        state: "completed",
        title: delta.patch || "Patch",
        output: "",
        // The bounded preview renders the card; the full diff loads on expand.
        display: delta.display,
        detail_loaded: false,
        meta: opts.step !== undefined ? { step: opts.step } : {},
      });
    }
  }

  if (delta.compaction !== undefined) {
    closeRunningStreams(message);
    const existing = findPart(message, partId);
    if (existing) {
      existing.type = "compaction";
      existing.state = "completed";
    } else {
      message.parts.push({
        id: partId,
        message_id: message.id,
        session_id: sessionId,
        type: "compaction",
        state: "completed",
        title: "Session compacted",
        output: "",
        meta: {},
      });
    }
  }

  if (delta.steer !== undefined) {
    // A user message injected into the running turn. The stream continues in
    // a NEW text part afterwards, so open text/reasoning streams close first.
    // Idempotent: a replayed event or a REST snapshot may already hold it.
    closeRunningStreams(message);
    const steerId = delta.steer_id ?? "";
    const existing = findPart(message, partId);
    if (existing) {
      existing.type = "steer";
      existing.state = "completed";
      if (!existing.output) existing.output = delta.steer;
      if (steerId) existing.meta = { ...existing.meta, steer_id: steerId };
    } else {
      message.parts.push({
        id: partId,
        message_id: message.id,
        session_id: sessionId,
        type: "steer",
        state: "completed",
        title: "",
        output: delta.steer,
        meta: steerId ? { steer_id: steerId } : {},
      });
    }
  }

  // The server assigns a position when the part is created. REST fetches
  // may race later socket events; applying that position to the live row
  // keeps newly merged snapshots in the same chronological order.
  if (opts.partPosition !== undefined) {
    const positioned = findPart(message, partId);
    if (positioned && positioned.position !== opts.partPosition) {
      positioned.position = opts.partPosition;
      partPositionChanged = true;
    }
  }
  // Text deltas mutate their existing part in place. Sorting/replacing the
  // array on every chunk needlessly invalidates consumers that derive maps
  // from part membership and IDs.
  if (message.parts.length !== initialPartCount || partPositionChanged) {
    const sortedParts = sortHarnessParts(message.parts);
    if (sortedParts.some((part, index) => part !== message.parts[index])) {
      message.parts = sortedParts;
    }
  }
  return message;
}

/** Replace the todo list for a session (`harness.todo_updated`). */
export function applyTodoUpdate(
  current: HarnessTodo[],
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
    position: event.part_position,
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
