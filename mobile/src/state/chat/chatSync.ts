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

/** The state a refresh started from; later changes make its result stale. */
interface RefreshStart extends SelectionContext {
  listGeneration: number;
  activeSessionId: string | null;
}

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
    if (this.workspaceId !== workspaceId) this.switchWorkspace(workspaceId);
    if (this.activeWorkspaceSessionsLoaded && !refreshSessions) return;
    const flight = this.sessionsFlightFor(workspaceId);
    try {
      await flight.promise;
    } finally {
      if (this.sessionsFlight === flight) this.sessionsFlight = null;
    }
  }

  /** Forget everything of the previous workspace and join the new one's room. */
  private switchWorkspace(workspaceId: string): void {
    this.releaseWorkspace?.();
    this.releaseWorkspace = null;
    this.workspaceGeneration += 1;
    this.selectionGeneration += 1;
    this.workspaceId = workspaceId;
    this.activeSessionId = null;
    this.sessions = [];
    for (const collection of [
      this.ownedSessionIds,
      this.trustedChildSessionIds,
      this.unlistedChanges,
      this.messagesBySession,
      this.todosBySession,
      this.permissionsById,
      this.questionsById,
      this.settledGates,
      this.steersBySession,
      this.scheduledBySession,
      this.steerRevisions,
      this.scheduledRevisions,
      this.sendFlights,
      this.createFlights,
      this.readFlights,
      this.unreadFlights,
      this.sessionRevisions,
      this.sessionTombstones,
      this.pendingSends,
    ])
      collection.clear();
    this.timeline.clear();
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

  /** The session list request of this workspace, joined when one travels. */
  private sessionsFlightFor(
    workspaceId: string,
  ): NonNullable<typeof this.sessionsFlight> {
    const workspaceGeneration = this.workspaceGeneration;
    const current = this.sessionsFlight;
    if (
      current?.workspaceId === workspaceId &&
      current.workspaceGeneration === workspaceGeneration
    )
      return current;
    const flight = {
      workspaceId,
      workspaceGeneration,
      promise: this.requestSessions(workspaceId),
    };
    this.sessionsFlight = flight;
    return flight;
  }

  private async requestSessions(workspaceId: string): Promise<void> {
    const revisions = new Map(this.sessionRevisions);
    const list = {
      workspaceId,
      workspaceGeneration: this.workspaceGeneration,
      listGeneration: ++this.sessionListGeneration,
    };
    if (!this.loading || this.error !== null) {
      this.loading = true;
      this.error = null;
      this.publish();
    }
    try {
      const rows = await this.client.harness.listSessions(workspaceId);
      if (this.listIsCurrent(list) && this.workspaceId === workspaceId)
        this.replaceSessions(rows, revisions);
    } catch (error) {
      if (this.listIsCurrent(list)) {
        this.loading = false;
        this.setLoadError(
          error,
          "Failed to load sessions",
          this.activeWorkspaceSessionsLoaded,
        );
      }
      throw error;
    } finally {
      if (this.listIsCurrent(list)) {
        this.loading = false;
        this.publish();
      }
    }
  }

  /** No newer workspace or session list request replaced this one. */
  private listIsCurrent(list: {
    workspaceGeneration: number;
    listGeneration: number;
  }): boolean {
    return (
      !this.disposed &&
      list.workspaceGeneration === this.workspaceGeneration &&
      list.listGeneration === this.sessionListGeneration
    );
  }

  /** The navigation is still the newest one in the same workspace. */
  private navigationIsCurrent(
    workspaceId: string,
    navigation: number,
  ): boolean {
    return (
      !this.disposed &&
      this.workspaceId === workspaceId &&
      navigation === this.navigationGeneration
    );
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
    const workspaceId = this.workspaceId;
    if (!workspaceId)
      throw new Error("Open a workspace before opening a session");
    // Without a request to wait for, the chat opens in this same tick.
    const listed =
      this.activeWorkspaceSessionsLoaded &&
      this.sessions.some((item) => item.id === sessionId);
    if (
      !listed &&
      !(await this.listSession(workspaceId, sessionId, navigation))
    )
      return;
    const session = this.sessions.find((item) => item.id === sessionId);
    if (session?.workspace_id !== workspaceId)
      throw new Error("Session does not belong to the active workspace");
    if (this.activeSessionId !== sessionId) {
      if (this.activeSessionId) this.touchTranscript(this.activeSessionId);
      this.selectionGeneration += 1;
      this.activeSessionId = sessionId;
    }
    const context: SelectionContext = {
      workspaceId,
      workspaceGeneration: this.workspaceGeneration,
      selectionGeneration: this.selectionGeneration,
    };
    this.loading = !this.messagesBySession.has(sessionId);
    this.error = null;
    this.touchTranscript(sessionId);
    this.publish();
    this.maybeMarkRead(sessionId);
    await this.showSession(sessionId, context);
  }

  /**
   * Load the session list until it has the session (a chat created on
   * another device needs a refresh); false when navigation moved on.
   */
  private async listSession(
    workspaceId: string,
    sessionId: string,
    navigation: number,
  ): Promise<boolean> {
    const hadLoadedSessions = this.activeWorkspaceSessionsLoaded;
    if (!hadLoadedSessions) await this.loadWorkspace(workspaceId);
    if (!this.navigationIsCurrent(workspaceId, navigation)) return false;
    if (
      !hadLoadedSessions ||
      this.sessions.some((item) => item.id === sessionId)
    )
      return true;
    await this.loadWorkspace(workspaceId, true);
    return this.navigationIsCurrent(workspaceId, navigation);
  }

  /**
   * The chat is shown once its own messages are there; subtasks and the
   * messages before the newest ones follow in the background.
   */
  private async showSession(
    sessionId: string,
    context: SelectionContext,
  ): Promise<void> {
    try {
      await this.fetchTimeline(sessionId, context);
      this.loadRest(sessionId, context);
    } catch (error) {
      if (this.selectionIsCurrent(context))
        this.setLoadError(error, "Failed to open session", this.showsChat);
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
    const started: RefreshStart = {
      workspaceId,
      workspaceGeneration: this.workspaceGeneration,
      selectionGeneration: this.selectionGeneration,
      listGeneration: ++this.sessionListGeneration,
      activeSessionId: this.activeSessionId,
    };
    const revisions = new Map(this.sessionRevisions);
    const initial = !this.activeWorkspaceSessionsLoaded;
    if (initial) this.loading = true;
    this.error = null;
    this.publish();
    try {
      const rows = await this.client.harness.listSessions(workspaceId);
      if (!this.refreshListIsCurrent(started)) return;
      this.replaceSessions(rows, revisions);
      await this.reloadOpenChat(started);
    } catch (error) {
      if (
        this.refreshListIsCurrent(started) &&
        this.selectionGeneration === started.selectionGeneration
      )
        this.setLoadError(error, "Failed to refresh chat", !initial);
      throw error;
    } finally {
      if (
        initial &&
        !this.disposed &&
        this.workspaceGeneration === started.workspaceGeneration
      ) {
        this.loading = false;
        this.publish();
      }
    }
  }

  /** No other workspace and no newer session list replaced the refresh's. */
  private refreshListIsCurrent(started: RefreshStart): boolean {
    return (
      this.listIsCurrent(started) && this.workspaceId === started.workspaceId
    );
  }

  /** Reload the chat that was open when the refresh began, if it still is. */
  private async reloadOpenChat(started: RefreshStart): Promise<void> {
    const { activeSessionId } = started;
    if (
      !activeSessionId ||
      this.selectionGeneration !== started.selectionGeneration ||
      this.activeSessionId !== activeSessionId
    )
      return;
    // A run that finished while the app was away is read once it is shown.
    this.maybeMarkRead(activeSessionId);
    const context: SelectionContext = started;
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
