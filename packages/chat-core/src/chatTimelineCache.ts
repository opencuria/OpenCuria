/**
 * What `ChatTimelineController` holds and for how long: request generations,
 * replaced rows, older-message counts, the loaded part details (pinned,
 * evicted and lightened in transcripts) and the transcript budget that
 * forgets sessions nobody shows or waits on.
 */
import type { HarnessMessage, HarnessPart, HarnessSession } from "./harness";
import { clonePart, loadedDetailFields } from "./harnessSnapshots";
import {
  collectAncestorSessions,
  collectDescendantSessionIds,
} from "./harnessSubtaskActivity";
import type {
  ChatTimelinePorts,
  ChatTimelineSnapshot,
} from "./chatTimelineTypes";
import { hydrateHarnessPart } from "./toolDisplay";

const DETAIL_PART_TYPES = ["tool", "reasoning", "patch", "compaction"];

/** UTF-16 strings, 8 bytes for other scalars, nothing for null/undefined. */
function scalarBytes(value: unknown): number {
  if (typeof value === "string") return value.length * 2;
  return typeof value === "number" ||
    typeof value === "boolean" ||
    typeof value === "bigint"
    ? 8
    : 0;
}

/** Own overhead of an array (slots) or object (keys), without its values. */
function containerBytes(raw: object): number {
  if (Array.isArray(raw)) return 24 + raw.length * 8;
  return Object.keys(raw).reduce(
    (total, key) => total + key.length * 2 + 8,
    32,
  );
}

/** The meta a light row keeps: only the step number. */
function lightMeta(part: HarnessPart): Record<string, unknown> {
  const step = part.meta?.["step"];
  return typeof step === "number" ? { step } : {};
}

/** A part whose heavy detail fields are loaded. */
function isLoadedDetail(raw: object): boolean {
  return (
    !Array.isArray(raw) &&
    "detail_loaded" in raw &&
    raw.detail_loaded === true &&
    "type" in raw &&
    DETAIL_PART_TYPES.includes(String(raw.type))
  );
}

/** A snapshot request in flight; `context` is its navigation identity. */
export interface Flight {
  sessionId: string;
  context: string;
  promise: Promise<void>;
}

export abstract class ChatTimelineCache<T extends ChatTimelineSnapshot> {
  protected epoch = 0;
  protected readonly versions = new Map<string, number>();
  protected readonly flights = new Map<string, Flight>();
  protected readonly detailVersions = new Map<string, number>();
  protected readonly detailFlights = new Map<
    string,
    { sessionId: string; context: string; promise: Promise<HarnessPart> }
  >();
  private readonly details = new Map<string, HarnessPart>();
  private readonly pins = new Set<string>();
  private readonly transcripts = new Map<string, number>();
  /** Rows an edit replaced, per session; they never come back. */
  protected readonly discarded = new Map<string, Set<string>>();
  /** Messages the server holds before the oldest one shown, per session. */
  protected readonly older = new Map<string, number>();
  protected readonly backfills = new Map<string, Promise<void>>();

  constructor(protected readonly ports: ChatTimelinePorts<T>) {}

  generation(sessionId: string): number {
    return this.versions.get(sessionId) ?? 0;
  }

  protected status(sessionId: string): HarnessSession["status"] | undefined {
    return this.ports.sessions().find((session) => session.id === sessionId)
      ?.status;
  }

  private pendingSessionIds(): string[] {
    return [
      ...new Set(
        [...this.flights.values(), ...this.detailFlights.values()].map(
          (flight) => flight.sessionId,
        ),
      ),
    ];
  }

  private pinnedSessionIds(): string[] {
    return [
      ...new Set(
        [...this.pins].map((key) => key.slice(0, key.lastIndexOf(":"))),
      ),
    ];
  }

  /** Invalidate without cancelling transport; late results have no authority. */
  invalidate(sessionId: string): void {
    this.versions.set(sessionId, this.generation(sessionId) + 1);
    for (const [key, flight] of this.flights) {
      if (flight.sessionId === sessionId) this.flights.delete(key);
    }
  }

  /** Whether the server holds messages older than those shown. */
  hasOlder(sessionId: string): boolean {
    return (this.older.get(sessionId) ?? 0) > 0;
  }

  /** A row an edit replaced; its late events must not bring it back. */
  isDiscarded(sessionId: string, messageId?: string): boolean {
    return Boolean(messageId && this.discarded.get(sessionId)?.has(messageId));
  }

  /** The loaded detail of a part, from the transcript or kept aside. */
  private knownDetail(
    sessionId: string,
    partId: string,
    previousParts: Map<string, HarnessPart>,
  ): HarnessPart | undefined {
    const prior = previousParts.get(partId);
    return prior?.detail_loaded ? prior : this.cachedDetail(sessionId, partId);
  }

  /**
   * A server message as shown: ids set, and stored details merged into the
   * rows the server sends without them. A row it sends whole is the newer one.
   */
  protected hydrate(
    sessionId: string,
    message: HarnessMessage,
    previousParts: Map<string, HarnessPart>,
  ): HarnessMessage {
    const parts = message.parts.map((raw) => {
      const cached = raw.detail_loaded
        ? undefined
        : this.knownDetail(sessionId, raw.id, previousParts);
      const merged = cached
        ? {
            ...raw,
            ...loadedDetailFields(cached),
            ...(cached.display ? { display: cached.display } : {}),
          }
        : raw;
      return hydrateHarnessPart({
        ...merged,
        session_id: sessionId,
        message_id: message.id,
      });
    });
    const content =
      message.role === "assistant" && !message.content
        ? parts
            .filter((part) => part.type === "text")
            .map((part) => part.output)
            .join("")
        : message.content;
    return { ...message, content, session_id: sessionId, parts };
  }

  invalidateDetails(sessionId: string, clear = false, lighten = false): void {
    this.detailVersions.set(
      sessionId,
      (this.detailVersions.get(sessionId) ?? 0) + 1,
    );
    for (const [key, flight] of this.detailFlights)
      if (flight.sessionId === sessionId) this.detailFlights.delete(key);
    if (clear) this.clearDetails(sessionId, lighten);
  }

  cachedDetail(sessionId: string, partId: string): HarnessPart | undefined {
    const key = `${sessionId}:${partId}`;
    const part = this.details.get(key);
    if (part) {
      this.details.delete(key);
      this.details.set(key, part);
    }
    return part && clonePart(part);
  }

  pinDetail(sessionId: string, partId: string, pinned: boolean): void {
    const key = `${sessionId}:${partId}`;
    if (pinned) {
      this.pins.add(key);
      this.cachedDetail(sessionId, partId);
    } else {
      this.pins.delete(key);
      this.trimDetails();
      this.trim();
    }
  }

  rememberDetail(sessionId: string, part: HarnessPart): void {
    if (!part.detail_loaded || !DETAIL_PART_TYPES.includes(part.type)) return;
    const key = `${sessionId}:${part.id}`;
    this.details.delete(key);
    this.details.set(key, clonePart({ ...part, session_id: sessionId }));
    this.trimDetails();
  }

  private lighten(sessionId: string, partId: string): void {
    const messages = this.ports.read(sessionId);
    if (!messages) return;
    this.ports.write(
      sessionId,
      messages.map((message) => {
        if (
          !message.parts.some(
            (part) => part.id === partId && part.detail_loaded,
          )
        )
          return message;
        return {
          ...message,
          parts: message.parts.map((part) =>
            part.id !== partId
              ? part
              : {
                  ...part,
                  input: part.type === "tool" ? { tool: part.tool ?? "" } : {},
                  output:
                    part.state === "error" && part.output === "Tool failed"
                      ? part.output
                      : "",
                  meta: lightMeta(part),
                  detail_loaded: false,
                },
          ),
        };
      }),
    );
  }

  protected trimDetails(): void {
    while (this.details.size > (this.ports.detailLimit ?? 100)) {
      const key = [...this.details.keys()].find(
        (candidate) =>
          !this.pins.has(candidate) && !this.detailFlights.has(candidate),
      );
      const part = key === undefined ? undefined : this.details.get(key);
      if (key === undefined || !part) break;
      this.details.delete(key);
      this.lighten(part.session_id, part.id);
    }
  }

  clearDetails(sessionId: string, lighten = false): void {
    for (const [key, part] of this.details) {
      if (part.session_id !== sessionId) continue;
      this.details.delete(key);
      this.pins.delete(key);
      if (lighten) this.lighten(sessionId, part.id);
    }
    for (const key of this.pins)
      if (key.startsWith(`${sessionId}:`)) this.pins.delete(key);
  }

  touch(sessionId: string, recalculate = false): void {
    const messages = this.ports.read(sessionId);
    if (!messages) return;
    const known = recalculate ? undefined : this.transcripts.get(sessionId);
    const bytes = known ?? this.estimateBytes(messages);
    this.transcripts.delete(sessionId);
    this.transcripts.set(sessionId, bytes);
  }

  /**
   * Approximate retained size of a transcript. Loaded details count twice
   * (they are also held in the detail cache); a value reachable twice counts
   * once, at its highest multiplier.
   */
  private estimateBytes(messages: HarnessMessage[]): number {
    const stack: { value: unknown; multiplier: number }[] = [
      { value: messages, multiplier: 1 },
    ];
    const visited = new WeakMap<object, number>();
    let bytes = 0;
    for (let next = stack.pop(); next; next = stack.pop()) {
      const { value, multiplier } = next;
      if (typeof value !== "object" || value === null) {
        bytes += scalarBytes(value) * multiplier;
        continue;
      }
      const raw = this.ports.unwrap?.(value) ?? value;
      const previous = visited.get(raw) ?? 0;
      if (previous >= multiplier) continue;
      const effective = isLoadedDetail(raw) ? multiplier * 2 : multiplier;
      visited.set(raw, effective);
      bytes += containerBytes(raw) * (effective - previous);
      for (const item of Object.values(raw))
        stack.push({ value: item, multiplier: effective });
    }
    return bytes;
  }

  /**
   * Keep the lineage family (ancestors and descendants) of every retained, busy,
   * loading or detail-pinned session, so the subtask UI around it stays whole.
   */
  private protectedSessionIds(): Set<string> {
    const sessions = this.ports.sessions();
    const roots = new Set<string>();
    for (const id of this.ports.retainedSessionIds()) if (id) roots.add(id);
    for (const session of sessions)
      if (session.status === "busy") roots.add(session.id);
    for (const id of this.pendingSessionIds()) roots.add(id);
    for (const id of this.pinnedSessionIds()) roots.add(id);
    const protectedIds = new Set<string>();
    for (const id of roots) {
      protectedIds.add(id);
      for (const ancestor of collectAncestorSessions(id, sessions))
        protectedIds.add(ancestor.id);
      for (const descendant of collectDescendantSessionIds(id, sessions))
        protectedIds.add(descendant);
    }
    return protectedIds;
  }

  trim(): void {
    const protectedIds = this.protectedSessionIds();
    const candidates = [...this.transcripts].filter(
      ([id]) => !protectedIds.has(id),
    );
    let count = candidates.length;
    let bytes = candidates.reduce((total, [, size]) => total + size, 0);
    for (const [id, size] of candidates) {
      if (
        count <= (this.ports.transcriptLimit ?? 4) &&
        bytes <= (this.ports.transcriptBudgetBytes ?? 16 * 1024 * 1024)
      )
        break;
      this.forget(id);
      this.ports.forget(id);
      count -= 1;
      bytes -= size;
    }
  }

  forget(sessionId: string): void {
    this.invalidate(sessionId);
    this.invalidateDetails(sessionId, true);
    this.transcripts.delete(sessionId);
    this.discarded.delete(sessionId);
    this.older.delete(sessionId);
  }

  clear(): void {
    this.epoch += 1;
    this.discarded.clear();
    this.older.clear();
    this.backfills.clear();
    this.versions.clear();
    this.detailVersions.clear();
    this.detailFlights.clear();
    this.flights.clear();
    this.details.clear();
    this.pins.clear();
    this.transcripts.clear();
  }
}
