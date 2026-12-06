/** Opening workspaces and chats, refreshing them and their read markers. */

import type { HarnessPart, HarnessSession } from "@opencuria/chat-core/harness";
import { shouldMarkViewedSessionRead } from "@opencuria/chat-core/harnessReadState";
import { clonePart } from "@opencuria/chat-core/harnessSnapshots";
import { collectDescendantSessionIds } from "@opencuria/chat-core/harnessSubtaskActivity";
import {
  ChatStore,
  EARLIER_DELAY_MS,
  TAIL_MESSAGES,
  type SelectionContext,
  type TimelinePrefetch,
} from "./chatStore";

/** Navigation and loading of `ChatController`; see `chatController.ts`. */
export abstract class ChatSync extends ChatStore {
  /** Load workspace session summaries and optionally open one session. */
  async openWorkspace(workspaceId: string, sessionId?: string): Promise<void> {
    const navigation = ++this.navigationGeneration;
    // The chat does not wait for the session list: both requests travel
    // together and the chat is shown as soon as the list is there too.
    let prefetch: TimelinePrefetch | null = null;
    if (
      sessionId &&
      (this.workspaceId !== workspaceId || !this.activeWorkspaceSessionsLoaded)
    ) {
      const abort = new AbortController();
      const promise = this.client.harness.timeline(sessionId, abort.signal, {
        limit: TAIL_MESSAGES,
      });
      // A failure surfaces where the response is used; unused, it is dropped.
      promise.catch(() => undefined);
      prefetch = {
        sessionId,
        promise,
        abort,
        taken: false,
        events: this.snapshotEvents,
      };
      this.prefetched = prefetch;
    }
    try {
      await this.loadWorkspace(workspaceId);
      if (this.disposed || navigation !== this.navigationGeneration) return;
      if (sessionId) await this.openSession(sessionId);
    } finally {
      if (prefetch) {
        // Navigation moved on, or the session is not here: nothing to wait for.
        if (!prefetch.taken) prefetch.abort.abort();
        if (this.prefetched === prefetch) this.prefetched = null;
      }
    }
  }

  protected async loadWorkspace(
    workspaceId: string,
    refreshSessions = false,
  ): Promise<void> {
    this.assertLive();
    if (!workspaceId) throw new Error("A workspace id is required");
    if (this.workspaceId !== workspaceId) {
      this.releaseWorkspace?.();
      this.releaseWorkspace = null;
      this.workspaceGeneration += 1;
      this.selectionGeneration += 1;
      this.workspaceId = workspaceId;
      this.activeSessionId = null;
      this.sessions = [];
      this.ownedSessionIds.clear();
      this.trustedChildSessionIds.clear();
      this.timeline.clear();
      this.messagesBySession.clear();
      this.todosBySession.clear();
      this.permissionsById.clear();
      this.questionsById.clear();
      this.steersBySession.clear();
      this.scheduledBySession.clear();
      this.steerRevisions.clear();
      this.scheduledRevisions.clear();
      this.sendFlights.clear();
      this.createFlights.clear();
      this.readFlights.clear();
      this.unreadFlights.clear();
      this.sessionRevisions.clear();
      this.sessionTombstones.clear();
      this.pendingSends.clear();
      this.pendingPrompt = null;
      this.preview = null;
      this.activeWorkspaceSessionsLoaded = false;
      this.sessionListGeneration += 1;
      this.sessionsFlight = null;
      this.loading = true;
      this.error = null;
      this.releaseWorkspace =
        this.client.realtime.subscribeWorkspace(workspaceId);
      this.connected = this.client.realtime.isConnected;
      this.publish();
    }

    const workspaceGeneration = this.workspaceGeneration;
    if (!this.activeWorkspaceSessionsLoaded || refreshSessions) {
      let flight = this.sessionsFlight;
      if (
        !flight ||
        flight.workspaceId !== workspaceId ||
        flight.workspaceGeneration !== workspaceGeneration
      ) {
        const revisions = new Map(this.sessionRevisions);
        const listGeneration = ++this.sessionListGeneration;
        if (!this.loading || this.error !== null) {
          this.loading = true;
          this.error = null;
          this.publish();
        }
        const request = (async () => {
          try {
            const rows = await this.client.harness.listSessions(workspaceId);
            if (
              this.disposed ||
              workspaceGeneration !== this.workspaceGeneration ||
              this.workspaceId !== workspaceId ||
              listGeneration !== this.sessionListGeneration
            )
              return;
            this.replaceSessions(rows, revisions);
          } catch (error) {
            if (
              workspaceGeneration === this.workspaceGeneration &&
              listGeneration === this.sessionListGeneration &&
              !this.disposed
            ) {
              this.loading = false;
              this.setError(error, "Failed to load sessions");
            }
            throw error;
          } finally {
            if (
              workspaceGeneration === this.workspaceGeneration &&
              listGeneration === this.sessionListGeneration &&
              !this.disposed
            ) {
              this.loading = false;
              this.publish();
            }
          }
        })();
        flight = { workspaceId, workspaceGeneration, promise: request };
        this.sessionsFlight = flight;
      }
      try {
        await flight.promise;
      } finally {
        if (this.sessionsFlight === flight) this.sessionsFlight = null;
      }
    }
  }

  /** Select a new empty composer state without creating a server session. */
  async newChat(workspaceId: string): Promise<void> {
    this.assertLive();
    const navigation = ++this.navigationGeneration;
    if (this.workspaceId !== workspaceId) await this.loadWorkspace(workspaceId);
    if (this.disposed || navigation !== this.navigationGeneration) return;
    if (this.activeSessionId !== null) {
      if (this.messagesBySession.has(this.activeSessionId))
        this.touchTranscript(this.activeSessionId);
      this.activeSessionId = null;
      this.selectionGeneration += 1;
    }
    this.loading = false;
    this.error = null;
    this.publish();
  }

  /** Open a session transcript, todos, descendant timelines, and pending gates. */
  async openSession(sessionId: string): Promise<void> {
    this.assertLive();
    const navigation = ++this.navigationGeneration;
    if (!this.workspaceId)
      throw new Error("Open a workspace before opening a session");
    const workspaceId = this.workspaceId;
    const hadLoadedSessions = this.activeWorkspaceSessionsLoaded;
    if (!this.activeWorkspaceSessionsLoaded)
      await this.loadWorkspace(workspaceId);
    if (
      this.disposed ||
      this.workspaceId !== workspaceId ||
      navigation !== this.navigationGeneration
    )
      return;
    if (
      hadLoadedSessions &&
      !this.sessions.some((item) => item.id === sessionId)
    ) {
      await this.loadWorkspace(workspaceId, true);
      if (
        this.disposed ||
        this.workspaceId !== workspaceId ||
        navigation !== this.navigationGeneration
      )
        return;
    }
    const session = this.sessions.find((item) => item.id === sessionId);
    if (!session || session.workspace_id !== this.workspaceId) {
      throw new Error("Session does not belong to the active workspace");
    }
    if (this.activeSessionId !== sessionId) {
      if (this.activeSessionId) this.touchTranscript(this.activeSessionId);
      this.selectionGeneration += 1;
      this.activeSessionId = sessionId;
    }
    const context = this.captureSelection()!;
    this.loading = !this.messagesBySession.has(sessionId);
    this.error = null;
    this.touchTranscript(sessionId);
    this.publish();
    this.maybeMarkRead(sessionId);
    try {
      // The chat is shown once its own messages are there; subtasks and the
      // messages before the newest ones follow in the background.
      await this.fetchTimeline(sessionId, context);
      this.loadRest(sessionId, context);
    } catch (error) {
      if (this.selectionIsCurrent(context))
        this.setError(error, "Failed to open session");
      throw error;
    } finally {
      if (this.selectionIsCurrent(context)) {
        this.loading = false;
        this.trimInactiveTranscripts();
        this.publish();
      }
    }
  }

  /** Everything of an open chat beyond its newest messages, without waiting. */
  protected loadRest(sessionId: string, context: SelectionContext): void {
    const subtasks = collectDescendantSessionIds(
      sessionId,
      this.sessions,
    ).filter((id) => id !== sessionId);
    // Every result publishes itself; failures leave the chat as it is shown
    // and are retried the next time it is opened or refreshed.
    for (const id of subtasks)
      void this.fetchTimeline(id, context).catch(() => undefined);
    setTimeout(() => {
      void this.timeline.backfill(sessionId, {
        isCurrent: () => this.selectionIsCurrent(context, sessionId),
      });
    }, EARLIER_DELAY_MS);
  }

  /** Reconcile server session summaries and the currently open lineage. */
  async refresh(): Promise<void> {
    this.assertLive();
    const workspaceId = this.workspaceId;
    if (!workspaceId) return;
    const workspaceGeneration = this.workspaceGeneration;
    const selectionGeneration = this.selectionGeneration;
    const activeSessionId = this.activeSessionId;
    const listGeneration = ++this.sessionListGeneration;
    const revisions = new Map(this.sessionRevisions);
    const initial = !this.activeWorkspaceSessionsLoaded;
    if (initial) this.loading = true;
    this.error = null;
    this.publish();
    try {
      const rows = await this.client.harness.listSessions(workspaceId);
      if (
        this.disposed ||
        this.workspaceId !== workspaceId ||
        this.workspaceGeneration !== workspaceGeneration ||
        this.sessionListGeneration !== listGeneration
      )
        return;
      this.replaceSessions(rows, revisions);
      if (
        this.selectionGeneration !== selectionGeneration ||
        this.activeSessionId !== activeSessionId ||
        !activeSessionId
      )
        return;
      // A run that finished while the app was away is read once it is shown.
      this.maybeMarkRead(activeSessionId);
      const context = { workspaceId, workspaceGeneration, selectionGeneration };
      const lineageIds = collectDescendantSessionIds(
        activeSessionId,
        this.sessions,
      );
      await Promise.all(
        lineageIds.map((id) => this.fetchTimeline(id, context, true)),
      );
      // Older messages that failed to load are retried.
      void this.timeline.backfill(activeSessionId, {
        isCurrent: () => this.selectionIsCurrent(context, activeSessionId),
      });
    } catch (error) {
      if (
        !this.disposed &&
        this.workspaceId === workspaceId &&
        this.workspaceGeneration === workspaceGeneration &&
        this.sessionListGeneration === listGeneration &&
        this.selectionGeneration === selectionGeneration
      ) {
        this.setError(error, "Failed to refresh chat");
      }
      throw error;
    } finally {
      if (
        !this.disposed &&
        this.workspaceGeneration === workspaceGeneration &&
        initial
      ) {
        this.loading = false;
        this.publish();
      }
    }
  }

  /** Persist a read marker. Pass `force` to clear a deliberate manual-unread flag. */
  async markRead(
    sessionId = this.activeSessionId,
    force = false,
  ): Promise<void> {
    if (!sessionId) return;
    const existing = this.readFlights.get(sessionId);
    if (existing) return existing;
    const session = this.sessions.find((item) => item.id === sessionId);
    if (session?.manual_unread && !force) return;
    return this.persistReadMarker(
      this.readFlights,
      sessionId,
      (row) => ({
        unread: false,
        manual_unread: force ? false : row.manual_unread,
      }),
      () => this.client.harness.markRead(sessionId),
    );
  }

  /** Set the persistent manual-unread marker. */
  async markUnread(sessionId = this.activeSessionId): Promise<void> {
    if (!sessionId) return;
    const existing = this.unreadFlights.get(sessionId);
    if (existing) return existing;
    return this.persistReadMarker(
      this.unreadFlights,
      sessionId,
      () => ({ unread: true, manual_unread: true }),
      () => this.client.harness.markUnread(sessionId),
    );
  }

  /** Show the marker at once; a failed request puts the previous one back. */
  private persistReadMarker(
    flights: Map<string, Promise<void>>,
    sessionId: string,
    marker: (
      session: HarnessSession,
    ) => Pick<HarnessSession, "unread" | "manual_unread">,
    request: () => Promise<unknown>,
  ): Promise<void> {
    const session = this.sessions.find((item) => item.id === sessionId);
    const context = this.captureSelection();
    const before = session
      ? { unread: session.unread, manual_unread: session.manual_unread }
      : null;
    if (session) {
      this.replaceSession(sessionId, { ...session, ...marker(session) });
      this.bumpSessionRevision(sessionId);
      this.publish();
    }
    const flight = (async () => {
      try {
        await request();
      } catch (error) {
        if (
          before &&
          context &&
          !this.disposed &&
          this.workspaceGeneration === context.workspaceGeneration
        ) {
          const current = this.sessions.find((item) => item.id === sessionId);
          if (current)
            this.replaceSession(sessionId, { ...current, ...before });
          this.publish();
        }
        throw error;
      }
    })().finally(() => {
      if (flights.get(sessionId) === flight) flights.delete(sessionId);
    });
    flights.set(sessionId, flight);
    return flight;
  }

  protected maybeMarkRead(sessionId: string): void {
    if (this.options.isVisible?.() === false) return;
    const session = this.sessions.find((item) => item.id === sessionId);
    if (shouldMarkViewedSessionRead(session))
      void this.markRead(sessionId).catch(() => undefined);
  }

  /** Hydrate one completed, lightweight timeline part; detail rows are LRU-bounded. */
  async requestPartDetail(
    sessionId: string,
    partId: string,
  ): Promise<HarnessPart> {
    this.assertLive();
    const context = this.captureSelection();
    if (!context || !this.isInActiveLineage(sessionId))
      throw new Error("Part is outside the active conversation");
    try {
      const part = await this.timeline.requestDetail(sessionId, partId, {
        context: `${String(context.workspaceGeneration)}:${String(context.selectionGeneration)}`,
        isCurrent: () => this.selectionIsCurrent(context, sessionId),
      });
      this.publish();
      return clonePart(part);
    } catch (error) {
      if (this.selectionIsCurrent(context))
        this.setError(error, "Failed to load part details");
      throw error;
    }
  }
}
