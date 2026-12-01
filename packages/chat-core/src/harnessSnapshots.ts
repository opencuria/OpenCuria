/**
 * Ordering and merging of harness REST snapshots with live client state:
 * message and part order, busy-turn merges, optimistic prompts, streams
 * left open by a missed idle event and copies of stored rows.
 */
import type { HarnessMessage, HarnessPart, HarnessPartState } from "./harness";

// --- Copies -----------------------------------------------------------------

/**
 * Copy of a part whose input, meta and display (with its preview and question
 * rows) can change without touching the stored, possibly frozen, part.
 */
export function clonePart(part: HarnessPart): HarnessPart {
  return {
    ...part,
    ...(part.input ? { input: { ...part.input } } : {}),
    ...(part.meta ? { meta: { ...part.meta } } : {}),
    ...(part.display
      ? {
          display: {
            ...part.display,
            ...(part.display.preview
              ? { preview: part.display.preview.map((line) => ({ ...line })) }
              : {}),
            ...(part.display.question_rows
              ? {
                  question_rows: part.display.question_rows.map((row) => ({
                    ...row,
                    ...(row.options
                      ? {
                          options: row.options.map((option) => ({ ...option })),
                        }
                      : {}),
                  })),
                }
              : {}),
          },
        }
      : {}),
  };
}

/** Copy of a message with copied parts and skill ids. */
export function cloneMessage(message: HarnessMessage): HarnessMessage {
  return {
    ...message,
    ...(message.skill_ids ? { skill_ids: [...message.skill_ids] } : {}),
    parts: message.parts.map(clonePart),
  };
}

/** True for optimistic local ids (`local-*`) with no backend row. */
export function isLocalId(id: string | undefined): boolean {
  return typeof id === "string" && id.startsWith("local-");
}

// --- Ordering ---------------------------------------------------------------

/** Persisted position of a message; undefined for rows the server lacks. */
export function messagePosition(message: HarnessMessage): number | undefined {
  const raw = message.position ?? message.message_position;
  return typeof raw === "number" && Number.isFinite(raw) ? raw : undefined;
}

function messageTime(message: HarnessMessage): number {
  if (!message.created_at) return Number.POSITIVE_INFINITY;
  const parsed = Date.parse(message.created_at);
  return Number.isFinite(parsed) ? parsed : Number.POSITIVE_INFINITY;
}

/**
 * Sort messages by backend `position`, falling back to creation order
 * (`created_at`, then id). Local optimistic rows without a position sort
 * after positioned rows but keep creation order among themselves.
 */
export function sortHarnessMessages<T extends HarnessMessage>(
  messages: T[],
): T[] {
  return [...messages].sort((a, b) => {
    const ap = messagePosition(a);
    const bp = messagePosition(b);
    if (ap !== undefined && bp !== undefined && ap !== bp) return ap - bp;
    if (ap !== undefined && bp === undefined) return -1;
    if (ap === undefined && bp !== undefined) return 1;
    const at = messageTime(a);
    const bt = messageTime(b);
    if (at !== bt) return at - bt;
    // A local/server live shell with no position is appended after its
    // user anchor; timestamp ties must not invert that observed order.
    return 0;
  });
}

export function partPosition(part: HarnessPart): number | undefined {
  const raw = part.position;
  return typeof raw === "number" && Number.isFinite(raw) ? raw : undefined;
}

/**
 * Sort parts by backend `position`, preserving observed order when
 * positions are missing or tied (stable sort, no id comparison).
 */
export function sortHarnessParts<T extends HarnessPart>(parts: T[]): T[] {
  return [...parts].sort((a, b) => {
    const ap = partPosition(a);
    const bp = partPosition(b);
    if (ap !== undefined && bp !== undefined && ap !== bp) return ap - bp;
    if (ap !== undefined && bp === undefined) return -1;
    if (ap === undefined && bp !== undefined) return 1;
    return 0;
  });
}

// --- Busy reconciliation -----------------------------------------------------

/**
 * Merge one live assistant turn into its server snapshot row.
 *
 * Messages and parts share their persisted IDs across sockets and REST.
 * Keep the longest known output and furthest lifecycle state for each ID,
 * and append live-only parts missing from a stale snapshot.
 */
function mergeAssistantParts(
  live: HarnessMessage,
  server: HarnessMessage,
): void {
  const liveById = new Map(live.parts.map((part) => [part.id, part]));
  const merged = server.parts.map((serverPart) => {
    const liveSame = liveById.get(serverPart.id);
    if (liveSame) {
      // Same row observed at two times: the longer output wins (stale
      // snapshot must not clobber already-streamed data), state moves
      // forward (pending → running → completed/error, never backwards).
      if (liveSame.output.length > serverPart.output.length) {
        serverPart.output = liveSame.output;
      }
      serverPart.state = furthestPartState(serverPart.state, liveSame.state);
      if (liveSame.display && !serverPart.display)
        serverPart.display = liveSame.display;
      if (liveSame.detail_loaded === false && !serverPart.detail_loaded) {
        serverPart.detail_loaded = false;
        if (liveSame.input?.["tool"] && !serverPart.input?.["tool"]) {
          serverPart.input = {
            ...serverPart.input,
            tool: liveSame.input["tool"],
          };
        }
      }
      // A lightweight timeline refresh must not discard details fetched while
      // the same session was idle.
      if (liveSame.detail_loaded && !serverPart.detail_loaded) {
        serverPart.input = liveSame.input;
        serverPart.output = liveSame.output;
        serverPart.meta = { ...serverPart.meta, ...liveSame.meta };
        serverPart.detail_loaded = true;
      }
      // Keep server position/id; merge any live-only meta keys.
      for (const [key, value] of Object.entries(liveSame.meta ?? {})) {
        if (serverPart.meta?.[key] === undefined && value !== undefined) {
          serverPart.meta = { ...serverPart.meta, [key]: value };
        }
      }
      return serverPart;
    }
    return serverPart;
  });
  const serverIds = new Set(server.parts.map((part) => part.id));
  for (const livePart of live.parts) {
    if (!serverIds.has(livePart.id)) merged.push(livePart);
  }

  server.parts = sortHarnessParts(merged);
  // Content mirrors the text stream: keep the longest known answer for
  // the same turn (stale snapshot must not truncate it).
  if (live.content.length > server.content.length) {
    server.content = live.content;
  }
}

function furthestPartState(
  a: HarnessPartState,
  b: HarnessPartState,
): HarnessPartState {
  const rank: Record<HarnessPartState, number> = {
    pending: 0,
    running: 1,
    completed: 2,
    error: 2,
  };
  // Errors are terminal: either side error wins over completed.
  if (a === "error" || b === "error") return "error";
  return rank[b] > rank[a] ? b : a;
}

/**
 * Keep locally streamed turns when a mid-run `fetchParts` snapshot races
 * the live socket deltas. Idle fetches should skip this and replace fully.
 *
 * Reconciliation is by message/part ID and position order — never by
 * comparing content lengths across turns. Same-turn rows merge (longest
 * known output wins per row so stale snapshots preserve already-received
 * data); optimistic prompts follow `reconcileOptimisticPrompts`. Messages
 * and parts sort by `position` with creation-order fallback.
 *
 * A snapshot lists the whole session and positions only grow, so a known
 * row it lacks survives only when it is newer than the snapshot's newest
 * row. Missing rows at or before that position were deleted on the server,
 * e.g. the suffix an edit replaced (from this or another client).
 */
export function mergeBusyFetchedMessages(
  previous: HarnessMessage[],
  incoming: HarnessMessage[],
): HarnessMessage[] {
  if (previous.length === 0) return sortHarnessMessages(incoming);
  if (incoming.length === 0) return previous;

  const prevById = new Map(previous.map((m) => [m.id, m]));
  const incomingIds = new Set(incoming.map((m) => m.id));

  // Same-turn merges (ids match): preserve already-streamed data when the
  // snapshot is stale.
  for (const serverMsg of incoming) {
    const live = prevById.get(serverMsg.id);
    if (!live) continue;
    if (live.role !== "assistant" || serverMsg.role !== "assistant") {
      // User rows: keep the server echo (positions/ids authoritative).
      continue;
    }
    if (live.completed_at != null && serverMsg.completed_at != null) continue;
    mergeAssistantParts(live, serverMsg);
  }

  // Keep live turns missing from a stale snapshot.
  const newest = incoming.reduce<number | undefined>((latest, message) => {
    const order = messagePosition(message);
    return order !== undefined && (latest === undefined || order > latest)
      ? order
      : latest;
  }, undefined);
  const extras: HarnessMessage[] = [];
  for (const live of previous) {
    // Optimistic prompts are handed over below.
    if (incomingIds.has(live.id) || isLocalId(live.id)) continue;
    if (live.role !== "assistant" && live.role !== "user") continue;
    // A live shell has no position yet; a positioned row the snapshot has
    // already passed is gone on the server.
    const order = messagePosition(live);
    if (order !== undefined && newest !== undefined && order <= newest)
      continue;
    extras.push(live);
  }

  const combined = sortHarnessMessages([...incoming, ...extras]);
  // Keep part order deterministic for every message.
  for (const message of combined) {
    message.parts = sortHarnessParts(message.parts);
  }
  return reconcileOptimisticPrompts(previous, combined);
}

/** True for a prompt shown before the server stored it (`local-user-*`). */
export function isOptimisticPrompt(message: HarnessMessage): boolean {
  return message.role === "user" && isLocalId(message.id);
}

/**
 * Hand optimistic prompts over to a server snapshot.
 *
 * `next` is the reconciled snapshot. A prompt the snapshot echoes passes its
 * `client_key` to the echo, so clients keep the bubble they already render;
 * a prompt the server has not stored yet stays. Rows known before keep their
 * keys. Only user rows the client did not know yet, after the last known
 * one, can echo: an identical earlier prompt never takes a new one's place.
 */
export function reconcileOptimisticPrompts(
  previous: HarnessMessage[],
  next: HarnessMessage[],
): HarnessMessage[] {
  const keys = new Map<string, string>();
  const known = new Set<string>();
  let lastKnownUser = -1;
  for (const message of previous) {
    if (isLocalId(message.id)) continue;
    known.add(message.id);
    if (message.client_key) keys.set(message.id, message.client_key);
    if (message.role === "user")
      lastKnownUser = Math.max(lastKnownUser, messagePosition(message) ?? -1);
  }
  const prompts = previous.filter(isOptimisticPrompt);
  if (!keys.size && !prompts.length) return next;
  const result = next.map((message) => {
    const key = keys.get(message.id);
    return key && message.client_key !== key
      ? { ...message, client_key: key }
      : message;
  });
  const claimed = new Set<number>();
  const pending: HarnessMessage[] = [];
  for (const prompt of prompts) {
    // The backend persists prompts stripped; compare the same text.
    const text = prompt.content.trim();
    const index = result.findIndex((message, position) => {
      if (claimed.has(position) || message.role !== "user") return false;
      if (isLocalId(message.id) || known.has(message.id)) return false;
      const order = messagePosition(message);
      return (
        (order === undefined || order > lastKnownUser) &&
        message.content.trim() === text
      );
    });
    if (index < 0) {
      // A copy: callers stamp snapshot rows, while `previous` may be frozen.
      if (!result.some((message) => message.id === prompt.id))
        pending.push({ ...prompt, parts: prompt.parts.map((p) => ({ ...p })) });
      continue;
    }
    claimed.add(index);
    result[index] = {
      ...result[index]!,
      client_key: prompt.client_key ?? prompt.id,
    };
  }
  return pending.length ? sortHarnessMessages([...result, ...pending]) : result;
}

const STREAM_PART_TYPES = new Set(["text", "reasoning"]);

/**
 * Coerce leftover running/pending text and reasoning parts to completed:
 * an idle session streams nothing, so an interrupted turn shows as final.
 */
export function settleOpenStreamParts(
  messages: HarnessMessage[],
): HarnessMessage[] {
  for (const message of messages) {
    for (const part of message.parts) {
      if (
        STREAM_PART_TYPES.has(part.type) &&
        (part.state === "running" || part.state === "pending")
      ) {
        part.state = "completed";
      }
    }
    message.parts = sortHarnessParts(message.parts);
  }
  return sortHarnessMessages(messages);
}
