/**
 * Shared owner of asynchronous transcript loading and retention.
 *
 * Framework adapters expose storage and notification ports
 * (`chatTimelineTypes.ts`). Request identity, stale-response rejection,
 * live/snapshot reconciliation and ranged loading live here, the cache and
 * retention policy in `ChatTimelineCache`, so Vue and React execute the same
 * state transitions.
 */
import type { HarnessMessage, HarnessPart, HarnessSession } from "./harness";
import {
  cloneMessage,
  clonePart,
  isOptimisticPrompt,
  mergeBusyFetchedMessages,
  messagePosition,
  reconcileOptimisticPrompts,
  settleOpenStreamParts,
  sortHarnessMessages,
  sortHarnessParts,
} from "./harnessSnapshots";
import { ChatTimelineCache, type Flight } from "./chatTimelineCache";
import type {
  ChatTimelineSnapshot,
  TimelineRange,
  TimelineRequest,
} from "./chatTimelineTypes";
import { withEditedPrompt } from "./optimisticPrompts";
import { itemAt } from "./lists";
import { joinedOutput } from "./streamedOutput";

/** The owner changed while transport was in flight; the response is obsolete. */
export class StaleChatRequestError extends Error {
  constructor() {
    super("Conversation changed while loading part details");
  }
}

/** Held messages a reload checks for a reply that is still streaming. */
const RECENT_MESSAGES = 6;

/** A request without a current-check, or one whose check passes. */
function stillCurrent(request: { isCurrent?: (() => boolean) | undefined }) {
  return !request.isCurrent || request.isCurrent();
}

/** Retain the latest live answer until a post-idle snapshot has arrived. */
function preserveLatestStream(
  previous: HarnessMessage[],
  incoming: HarnessMessage[],
): HarnessMessage[] {
  const live = [...previous]
    .reverse()
    .find((message) => message.role === "assistant");
  if (!live) return settleOpenStreamParts(incoming);
  const index = incoming.findIndex((message) => message.id === live.id);
  const stored = incoming[index];
  const next = [...incoming];
  if (!stored) {
    if (live.completed_at == null) next.push(cloneMessage(live));
  } else if (stored.completed_at == null) {
    next[index] = withLiveStream(cloneMessage(stored), live);
  }
  return sortHarnessMessages(next);
}

/** The server copy of a streaming answer, topped up with what was seen live. */
function withLiveStream(
  server: HarnessMessage,
  live: HarnessMessage,
): HarnessMessage {
  if (server.content.length < live.content.length)
    server.content = live.content;
  const parts = new Map(server.parts.map((part) => [part.id, part]));
  for (const part of live.parts) {
    const stored = parts.get(part.id);
    if (!stored) server.parts.push(clonePart(part));
    else {
      const joined = joinedOutput(stored, part);
      if (joined.output.length > stored.output.length) {
        Object.assign(stored, clonePart(part), joined);
        if (!joined.missed) delete stored.missed;
      }
    }
  }
  server.parts = sortHarnessParts(server.parts);
  if (!server.model && live.model) server.model = live.model;
  if (!server.reasoning_effort && live.reasoning_effort)
    server.reasoning_effort = live.reasoning_effort;
  return server;
}

interface BackfillRequest {
  isCurrent?: () => boolean;
  /** Pages to load at most; the whole chat by default. */
  pages?: number;
}

/** A part of a transcript together with the transcript holding it. */
interface FoundPart {
  messages: HarnessMessage[];
  part: HarnessPart;
}

export class ChatTimelineController<
  T extends ChatTimelineSnapshot,
> extends ChatTimelineCache<T> {
  async fetch(
    sessionId: string,
    request: TimelineRequest<T> = {},
  ): Promise<void> {
    const context = request.context ?? "";
    const key = `${sessionId}:${request.variant ?? ""}`;
    const existing = this.flights.get(key);
    if (existing?.context === context)
      return this.followFlight(sessionId, existing, request);
    if (!stillCurrent(request)) return;
    const flight: Flight = { sessionId, context, promise: Promise.resolve() };
    flight.promise = this.loadSnapshot(sessionId, request).finally(() => {
      if (this.flights.get(key) === flight) this.flights.delete(key);
      this.trim();
      this.ports.onSettled?.();
    });
    this.flights.set(key, flight);
    return flight.promise;
  }

  /** Share a flight of the same context, or refresh once it settled. */
  private async followFlight(
    sessionId: string,
    existing: Flight,
    request: TimelineRequest<T>,
  ): Promise<void> {
    if (!request.refreshAfterExisting) return existing.promise;
    await existing.promise.catch(() => undefined);
    if (!stillCurrent(request)) return;
    return this.fetch(sessionId, { ...request, refreshAfterExisting: false });
  }

  /**
   * One snapshot request. Its generation, the status it saw and the snapshot
   * hook are taken when it starts; a newer request makes its result obsolete.
   */
  private async loadSnapshot(
    sessionId: string,
    request: TimelineRequest<T>,
  ): Promise<void> {
    const epoch = this.epoch;
    const generation = this.generation(sessionId) + 1;
    this.versions.set(sessionId, generation);
    const statusAtRequest = this.status(sessionId);
    const onSnapshot = request.prepare?.() ?? request.onSnapshot;
    const current = () =>
      epoch === this.epoch &&
      generation === this.generation(sessionId) &&
      stillCurrent(request);
    try {
      const loaded = await this.loadJoined(sessionId, request.full, current);
      if (!loaded) return;
      this.apply(sessionId, loaded.messages, statusAtRequest);
      await onSnapshot?.(loaded.snapshot);
    } catch (error) {
      if (!current()) return;
      if (this.ports.onError) this.ports.onError(error, sessionId);
      else throw error;
    }
  }

  /** The snapshot and the messages it stands for; undefined once obsolete. */
  private async loadJoined(
    sessionId: string,
    full: boolean | undefined,
    current: () => boolean,
  ): Promise<{ snapshot: T; messages: HarnessMessage[] } | undefined> {
    const range = this.rangeFor(sessionId, full);
    const snapshot = await (range
      ? this.ports.load(sessionId, range)
      : this.ports.load(sessionId));
    if (!current()) return undefined;
    const messages = this.joinRange(sessionId, snapshot, range);
    if (messages) return { snapshot, messages };
    // The messages held no longer match the server's: start over.
    const complete = await this.ports.load(sessionId);
    if (!current()) return undefined;
    this.older.delete(sessionId);
    return { snapshot: complete, messages: complete.messages };
  }

  /**
   * What a load needs to ask for. The first load of a chat takes its newest
   * messages. A reload takes everything from the last two held messages, or
   * from the first recent one still streaming, on: older ones are final.
   */
  private rangeFor(
    sessionId: string,
    full: boolean | undefined,
  ): TimelineRange | undefined {
    const limit = this.ports.tailLimit;
    if (!limit || full) return undefined;
    const held = (this.ports.read(sessionId) ?? [])
      .filter((message) => !isOptimisticPrompt(message))
      .flatMap((message) => {
        const position = messagePosition(message);
        return position === undefined ? [] : [{ message, position }];
      })
      .sort((a, b) => a.position - b.position);
    if (!held.length) return { limit };
    // Only the newest messages can still be streaming; older ones that never
    // finished are leftovers of interrupted runs and stay as they are.
    const recent = held.slice(-RECENT_MESSAGES);
    const streaming = recent.find(
      ({ message }) =>
        message.role === "assistant" && message.completed_at == null,
    );
    return {
      since: Math.min(
        itemAt(held, Math.max(0, held.length - 2)).position,
        streaming?.position ?? Number.POSITIVE_INFINITY,
      ),
    };
  }

  /**
   * The messages a ranged response stands for: every message of the session
   * up to its newest, or null when the held messages contradict the server's
   * count and only a complete load can be trusted.
   */
  private joinRange(
    sessionId: string,
    snapshot: T,
    range: TimelineRange | undefined,
  ): HarnessMessage[] | null {
    if (!range) {
      this.older.delete(sessionId);
      return snapshot.messages;
    }
    const { since } = range;
    if (since === undefined) {
      this.older.set(sessionId, snapshot.older_count);
      return snapshot.messages;
    }
    const retained = (this.ports.read(sessionId) ?? []).filter((message) => {
      const position = messagePosition(message);
      return (
        !isOptimisticPrompt(message) &&
        position !== undefined &&
        position < since
      );
    });
    const missing = this.older.get(sessionId) ?? 0;
    return retained.length + missing === snapshot.older_count
      ? [...retained, ...snapshot.messages]
      : null;
  }

  /**
   * Load the messages before the oldest one shown, a page at a time, until
   * the whole chat is there or `pages` were added. Pages never touch the
   * newer messages. Never rejects: a failed page ends the run and `hasOlder`
   * stays true.
   */
  backfill(sessionId: string, request: BackfillRequest = {}): Promise<void> {
    const existing = this.backfills.get(sessionId);
    if (existing) return existing;
    const promise = this.runBackfill(sessionId, request)
      // A failed page leaves the shown messages as they are; the next
      // backfill carries on where this one stopped.
      .catch(() => undefined)
      .finally(() => {
        if (this.backfills.get(sessionId) === promise)
          this.backfills.delete(sessionId);
      });
    this.backfills.set(sessionId, promise);
    return promise;
  }

  private async runBackfill(
    sessionId: string,
    request: BackfillRequest,
  ): Promise<void> {
    const epoch = this.epoch;
    let remaining = request.pages ?? Number.POSITIVE_INFINITY;
    while (
      remaining-- > 0 &&
      this.hasOlder(sessionId) &&
      epoch === this.epoch &&
      stillCurrent(request)
    ) {
      if ((await this.backfillPage(sessionId, epoch)) === "done") return;
    }
  }

  /** Load and put in front one page of older messages; "done" ends the run. */
  private async backfillPage(
    sessionId: string,
    epoch: number,
  ): Promise<"more" | "done"> {
    const oldest = this.oldestPosition(sessionId);
    if (oldest === undefined) return "done";
    const snapshot = await this.ports.load(sessionId, {
      limit: this.ports.pageLimit ?? 100,
      before: oldest,
    });
    // A complete reload or forgotten chat leaves nothing to add.
    if (epoch !== this.epoch || !this.hasOlder(sessionId)) return "done";
    // The transcript was replaced meanwhile: the page no longer adjoins it.
    if (this.oldestPosition(sessionId) !== oldest) return "more";
    if (this.prepend(sessionId, snapshot)) return "more";
    this.older.delete(sessionId);
    return "done";
  }

  private oldestPosition(sessionId: string): number | undefined {
    let oldest: number | undefined;
    for (const message of this.ports.read(sessionId) ?? []) {
      const position = messagePosition(message);
      if (position !== undefined && (oldest === undefined || position < oldest))
        oldest = position;
    }
    return oldest;
  }

  /** Put a page of older messages in front; false when it added nothing. */
  private prepend(sessionId: string, snapshot: T): boolean {
    const shown = this.ports.read(sessionId);
    const oldest = this.oldestPosition(sessionId);
    if (!shown || oldest === undefined) return false;
    const known = new Set(shown.map((message) => message.id));
    const page = snapshot.messages.filter(
      (message) =>
        !known.has(message.id) &&
        !this.isDiscarded(sessionId, message.id) &&
        (messagePosition(message) ?? Number.POSITIVE_INFINITY) < oldest,
    );
    if (!page.length) return false;
    this.ports.write(
      sessionId,
      sortHarnessMessages([
        ...page.map((message) => this.hydrate(sessionId, message, new Map())),
        ...shown,
      ]),
    );
    this.older.set(sessionId, snapshot.older_count);
    this.touch(sessionId, true);
    this.ports.onChange?.(sessionId);
    return true;
  }

  /** Refresh only after every pre-terminal request for this session settles. */
  async refreshAfterIdle(
    sessionId: string,
    request: TimelineRequest<T> = {},
  ): Promise<void> {
    await Promise.allSettled(
      [...this.flights.values()]
        .filter((flight) => flight.sessionId === sessionId)
        .map((flight) => flight.promise),
    );
    if (!request.isCurrent || request.isCurrent())
      await this.fetch(sessionId, request);
  }

  /**
   * Send an edited prompt; `send` performs the request. The transcript ends
   * with the new text at once. The rows it replaces never return: snapshots
   * requested before the server answered lose their authority, and later ones
   * skip them. A rejected edit restores the transcript it replaced.
   */
  async edit<R>(
    sessionId: string,
    messageId: string,
    prompt: { content: string; skillIds?: string[] },
    send: () => Promise<R>,
  ): Promise<R> {
    const previous = this.ports.read(sessionId);
    const edited = previous && withEditedPrompt(previous, messageId, prompt);
    const release = this.discardRows(sessionId, edited?.replaced ?? []);
    // Snapshots in flight, e.g. after Stop, still hold the replaced rows.
    this.invalidate(sessionId);
    this.invalidateDetails(sessionId);
    if (edited) {
      this.ports.write(sessionId, edited.messages);
      this.touch(sessionId, true);
    }
    try {
      const result = await send();
      // A snapshot requested during admission may predate the replacement.
      this.invalidate(sessionId);
      return result;
    } catch (error) {
      this.invalidate(sessionId);
      release();
      if (previous && edited)
        this.restoreWhileShown(sessionId, previous, edited.prompt.id);
      throw error;
    }
  }

  /** Mark rows an edit replaced; the returned function takes the marks back. */
  private discardRows(sessionId: string, rows: HarnessMessage[]): () => void {
    const discarded = this.discarded.get(sessionId) ?? new Set<string>();
    const added = rows
      .map((message) => message.id)
      .filter((id) => !discarded.has(id));
    for (const id of added) discarded.add(id);
    if (discarded.size) this.discarded.set(sessionId, discarded);
    return () => {
      for (const id of added) discarded.delete(id);
      if (!discarded.size && this.discarded.get(sessionId) === discarded)
        this.discarded.delete(sessionId);
    };
  }

  /** Only while the edit is still shown; a forgotten chat stays forgotten. */
  private restoreWhileShown(
    sessionId: string,
    previous: HarnessMessage[],
    promptId: string,
  ): void {
    const shown = this.ports.read(sessionId);
    if (!shown?.some((message) => message.id === promptId)) return;
    this.ports.write(sessionId, previous);
    this.touch(sessionId, true);
  }

  private apply(
    sessionId: string,
    messages: HarnessMessage[],
    statusAtRequest: HarnessSession["status"] | undefined,
  ): void {
    const previous = this.ports.read(sessionId) ?? [];
    const previousParts = new Map(
      previous.flatMap((message) =>
        message.parts.map((part) => [part.id, part] as const),
      ),
    );
    const incoming = sortHarnessMessages(
      messages
        .filter((message) => !this.isDiscarded(sessionId, message.id))
        .map((message) => this.hydrate(sessionId, message, previousParts)),
    );
    // Prompts still on their way survive every snapshot until echoed.
    const reconciled =
      this.status(sessionId) === "busy"
        ? mergeBusyFetchedMessages(previous.map(cloneMessage), incoming)
        : reconcileOptimisticPrompts(
            previous,
            statusAtRequest === "busy"
              ? preserveLatestStream(previous, incoming)
              : settleOpenStreamParts(incoming),
          );
    for (const message of reconciled) {
      message.session_id = sessionId;
      for (const part of message.parts) {
        part.session_id = sessionId;
        part.message_id = message.id;
      }
    }
    this.ports.write(sessionId, reconciled);
    // Remember after publication: eviction must also lighten this new snapshot.
    for (const message of reconciled) {
      for (const part of message.parts) this.rememberDetail(sessionId, part);
    }
    this.touch(sessionId, true);
  }

  /** Load details under the same freshness and immutable storage contract. */
  async requestDetail(
    sessionId: string,
    partId: string,
    request: {
      context?: string;
      isCurrent?: () => boolean;
    } = {},
  ): Promise<HarnessPart> {
    if (!stillCurrent(request))
      throw new Error("Part is outside the active conversation");
    const cached = this.cachedDetail(sessionId, partId);
    if (cached) return cached;
    const key = `${sessionId}:${partId}`;
    const context = request.context ?? "";
    const existing = this.detailFlights.get(key);
    if (existing?.context === context) return existing.promise;
    const part = this.completedPart(sessionId, partId);
    if (part.detail_loaded) {
      this.rememberDetail(sessionId, part);
      return clonePart(part);
    }
    const loadDetail = this.ports.loadDetail?.bind(this.ports);
    if (!loadDetail) throw new Error("Part detail transport is not configured");
    const flight = { sessionId, context, promise: Promise.resolve(part) };
    flight.promise = this.fetchDetail(
      sessionId,
      partId,
      () => loadDetail(sessionId, partId),
      request,
    ).finally(() => {
      if (this.detailFlights.get(key) === flight)
        this.detailFlights.delete(key);
      this.trimDetails();
      this.trim();
    });
    this.detailFlights.set(key, flight);
    return flight.promise;
  }

  private findPart(sessionId: string, partId: string): FoundPart | undefined {
    const messages = this.ports.read(sessionId);
    const part = messages
      ?.flatMap((message) => message.parts)
      .find((item) => item.id === partId);
    return messages && part && { messages, part };
  }

  /** The shown part, which must have finished: only then has it details. */
  private completedPart(sessionId: string, partId: string): HarnessPart {
    const found = this.findPart(sessionId, partId);
    if (!found) throw new Error("Part is no longer available");
    if (found.part.state === "pending" || found.part.state === "running")
      throw new Error("Details are not available until the part is complete");
    return found.part;
  }

  /**
   * Fetch a part's detail and store it in the transcript and the detail
   * cache, unless the conversation or its details changed meanwhile.
   */
  private async fetchDetail(
    sessionId: string,
    partId: string,
    load: () => Promise<HarnessPart>,
    request: { isCurrent?: () => boolean },
  ): Promise<HarnessPart> {
    const version = this.detailVersions.get(sessionId) ?? 0;
    const epoch = this.epoch;
    const detail = await load();
    if (
      epoch !== this.epoch ||
      version !== (this.detailVersions.get(sessionId) ?? 0) ||
      !stillCurrent(request)
    )
      throw new StaleChatRequestError();
    const found = this.findPart(sessionId, partId);
    if (
      !found ||
      found.part.state === "pending" ||
      found.part.state === "running"
    )
      throw new Error("Part changed while loading details");
    const { messages, part: current } = found;
    const merged: HarnessPart = {
      ...current,
      ...detail,
      session_id: sessionId,
      ...(current.message_id === undefined
        ? {}
        : { message_id: current.message_id }),
      detail_loaded: true,
    };
    this.ports.write(
      sessionId,
      messages.map((message) =>
        !message.parts.some((item) => item.id === partId)
          ? message
          : {
              ...message,
              parts: message.parts.map((item) =>
                item.id === partId ? clonePart(merged) : item,
              ),
            },
      ),
    );
    this.rememberDetail(sessionId, merged);
    this.touch(sessionId, true);
    return clonePart(merged);
  }
}
