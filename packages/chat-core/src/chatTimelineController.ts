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
  isOptimisticPrompt,
  mergeBusyFetchedMessages,
  messagePosition,
  reconcileOptimisticPrompts,
  settleOpenStreamParts,
  sortHarnessMessages,
  sortHarnessParts,
} from "./harnessSnapshots";
import {
  ChatTimelineCache,
  cloneTimelineMessage,
  cloneTimelinePart,
  type Flight,
} from "./chatTimelineCache";
import type {
  ChatTimelineSnapshot,
  TimelineRange,
  TimelineRequest,
} from "./chatTimelineTypes";
import { withEditedPrompt } from "./optimisticPrompts";

/** The owner changed while transport was in flight; the response is obsolete. */
export class StaleChatRequestError extends Error {
  constructor() {
    super("Conversation changed while loading part details");
  }
}

/** Held messages a reload checks for a reply that is still streaming. */
const RECENT_MESSAGES = 6;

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
  const next = [...incoming];
  if (index < 0) {
    if (live.completed_at == null) next.push(cloneTimelineMessage(live));
  } else {
    const server = cloneTimelineMessage(next[index]!);
    if (server.completed_at == null) {
      if (server.content.length < live.content.length)
        server.content = live.content;
      const parts = new Map(server.parts.map((part) => [part.id, part]));
      for (const part of live.parts) {
        const stored = parts.get(part.id);
        if (!stored) server.parts.push(cloneTimelinePart(part));
        else if (stored.output.length < part.output.length)
          Object.assign(stored, cloneTimelinePart(part));
      }
      server.parts = sortHarnessParts(server.parts);
      server.model ||= live.model;
      server.reasoning_effort ||= live.reasoning_effort;
      next[index] = server;
    }
  }
  return sortHarnessMessages(next);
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
    if (existing?.context === context) {
      if (!request.refreshAfterExisting) return existing.promise;
      await existing.promise.catch(() => undefined);
      if (request.isCurrent && !request.isCurrent()) return;
      return this.fetch(sessionId, { ...request, refreshAfterExisting: false });
    }
    if (request.isCurrent && !request.isCurrent()) return;
    const epoch = this.epoch;
    const generation = this.generation(sessionId) + 1;
    this.versions.set(sessionId, generation);
    const statusAtRequest = this.status(sessionId);
    const onSnapshot = request.prepare?.() ?? request.onSnapshot;
    const current = () =>
      epoch === this.epoch &&
      generation === this.generation(sessionId) &&
      (!request.isCurrent || request.isCurrent());
    const flight: Flight = { sessionId, context, promise: Promise.resolve() };
    flight.promise = (async () => {
      try {
        const range = this.rangeFor(sessionId, request.full);
        let snapshot = await (range
          ? this.ports.load(sessionId, range)
          : this.ports.load(sessionId));
        if (!current()) return;
        let messages = this.joinRange(sessionId, snapshot, range);
        if (!messages) {
          // The messages held no longer match the server's: start over.
          snapshot = await this.ports.load(sessionId);
          if (!current()) return;
          this.older.delete(sessionId);
          messages = snapshot.messages;
        }
        this.apply(sessionId, messages, statusAtRequest);
        await onSnapshot?.(snapshot);
      } catch (error) {
        if (!current()) return;
        if (this.ports.onError) this.ports.onError(error);
        else throw error;
      }
    })().finally(() => {
      if (this.flights.get(key) === flight) this.flights.delete(key);
      this.trim();
      this.ports.onSettled?.();
    });
    this.flights.set(key, flight);
    return flight.promise;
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
        held[Math.max(0, held.length - 2)]!.position,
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
    if (range.since === undefined) {
      this.older.set(sessionId, snapshot.older_count);
      return snapshot.messages;
    }
    const retained = (this.ports.read(sessionId) ?? []).filter((message) => {
      const position = messagePosition(message);
      return (
        !isOptimisticPrompt(message) &&
        position !== undefined &&
        position < range.since!
      );
    });
    const missing = this.older.get(sessionId) ?? 0;
    return retained.length + missing === snapshot.older_count
      ? [...retained, ...snapshot.messages]
      : null;
  }

  /**
   * Load the messages before the oldest one shown, a page at a time, until
   * the whole chat is there. Pages never touch the newer messages. Never
   * rejects: a failed page ends the run and `hasOlder` stays true.
   */
  backfill(
    sessionId: string,
    request: { isCurrent?: () => boolean } = {},
  ): Promise<void> {
    const existing = this.backfills.get(sessionId);
    if (existing) return existing;
    const epoch = this.epoch;
    const promise = (async () => {
      while (this.hasOlder(sessionId)) {
        if (epoch !== this.epoch || (request.isCurrent && !request.isCurrent()))
          return;
        const oldest = this.oldestPosition(sessionId);
        if (oldest === undefined) return;
        const snapshot = await this.ports.load(sessionId, {
          limit: this.ports.pageLimit ?? 100,
          before: oldest,
        });
        // A complete reload or forgotten chat leaves nothing to add.
        if (epoch !== this.epoch || !this.hasOlder(sessionId)) return;
        // The transcript was replaced meanwhile: the page no longer adjoins it.
        if (this.oldestPosition(sessionId) !== oldest) continue;
        if (!this.prepend(sessionId, snapshot)) {
          this.older.delete(sessionId);
          return;
        }
      }
    })()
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
    const discarded = this.discarded.get(sessionId) ?? new Set<string>();
    const added = (edited?.replaced ?? [])
      .map((message) => message.id)
      .filter((id) => !discarded.has(id));
    for (const id of added) discarded.add(id);
    if (discarded.size) this.discarded.set(sessionId, discarded);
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
      for (const id of added) discarded.delete(id);
      if (!discarded.size && this.discarded.get(sessionId) === discarded)
        this.discarded.delete(sessionId);
      // Only while the edit is still shown; a forgotten chat stays forgotten.
      const shown = this.ports.read(sessionId);
      if (
        previous &&
        edited &&
        shown?.some((message) => message.id === edited.prompt.id)
      ) {
        this.ports.write(sessionId, previous);
        this.touch(sessionId, true);
      }
      throw error;
    }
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
        ? mergeBusyFetchedMessages(previous.map(cloneTimelineMessage), incoming)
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
    if (request.isCurrent && !request.isCurrent())
      throw new Error("Part is outside the active conversation");
    const cached = this.cachedDetail(sessionId, partId);
    if (cached) return cached;
    const key = `${sessionId}:${partId}`;
    const context = request.context ?? "";
    const existing = this.detailFlights.get(key);
    if (existing?.context === context) return existing.promise;
    const find = () =>
      this.ports
        .read(sessionId)
        ?.flatMap((message) => message.parts)
        .find((part) => part.id === partId);
    const part = find();
    if (!part) throw new Error("Part is no longer available");
    if (part.state === "pending" || part.state === "running")
      throw new Error("Details are not available until the part is complete");
    if (part.detail_loaded) {
      this.rememberDetail(sessionId, part);
      return cloneTimelinePart(part);
    }
    if (!this.ports.loadDetail)
      throw new Error("Part detail transport is not configured");
    const version = this.detailVersions.get(sessionId) ?? 0;
    const epoch = this.epoch;
    const flight = { sessionId, context, promise: Promise.resolve(part) };
    flight.promise = (async () => {
      const detail = await this.ports.loadDetail!(sessionId, partId);
      if (
        epoch !== this.epoch ||
        version !== (this.detailVersions.get(sessionId) ?? 0) ||
        (request.isCurrent && !request.isCurrent())
      )
        throw new StaleChatRequestError();
      const current = find();
      if (
        !current ||
        current.state === "pending" ||
        current.state === "running"
      )
        throw new Error("Part changed while loading details");
      const merged = {
        ...current,
        ...detail,
        session_id: sessionId,
        message_id: current.message_id,
        detail_loaded: true,
      };
      const messages = this.ports.read(sessionId)!;
      this.ports.write(
        sessionId,
        messages.map((message) =>
          !message.parts.some((item) => item.id === partId)
            ? message
            : {
                ...message,
                parts: message.parts.map((item) =>
                  item.id === partId ? cloneTimelinePart(merged) : item,
                ),
              },
        ),
      );
      this.rememberDetail(sessionId, merged);
      this.touch(sessionId, true);
      return cloneTimelinePart(merged);
    })().finally(() => {
      if (this.detailFlights.get(key) === flight)
        this.detailFlights.delete(key);
      this.trimDetails();
      this.trim();
    });
    this.detailFlights.set(key, flight);
    return flight.promise;
  }
}
