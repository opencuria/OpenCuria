/**
 * State of one mobile harness chat view: sessions, transcripts, gates and
 * queues, the published snapshot and the selection guards every request uses.
 *
 * `subscribe` and `getSnapshot` follow React's `useSyncExternalStore` contract:
 * snapshots are referentially stable until the controller publishes a change.
 * Stream updates copy only the affected message and its parts, so a previous
 * snapshot is never mutated and unrelated transcript rows retain their identity.
 */

import type { OpenCuriaClient } from "@opencuria/client/client";
import type {
  HarnessMessage,
  HarnessPermissionRequest,
  HarnessQuestionRequest,
  HarnessScheduledMessage,
  HarnessSession,
  HarnessSteer,
  HarnessTodo,
} from "@opencuria/chat-core/harness";
import {
  collectAncestorSessions,
  collectDescendantSessionIds,
} from "@opencuria/chat-core/harnessSubtaskActivity";
import { ChatTimelineController } from "@opencuria/chat-core/chatTimelineController";
import type { TimelineRange } from "@opencuria/chat-core/chatTimelineTypes";
import type { HarnessTimeline } from "@opencuria/client/types/harness";
import {
  EMPTY_MESSAGES,
  EMPTY_SCHEDULED,
  EMPTY_STEERS,
  EMPTY_TODOS,
  cloneQuestionRequest,
  cloneScheduledMessage,
  cloneSession,
  cloneTodo,
  freezeMessages,
  type ChatControllerSnapshot,
} from "./chatSnapshot";
import { SnapshotList } from "./snapshotList";
import { nonEmpty } from "@opencuria/chat-core/text";
import { errorMessage } from "../errors";

/** Messages a chat opens with; the rest is added in front afterwards. */
export const TAIL_MESSAGES = 30;
/** Pause before older messages are added, so the list can place the newest. */
export const EARLIER_DELAY_MS = 300;
/** Messages per page while the earlier ones load. */
const EARLIER_PAGE_MESSAGES = 100;

export interface SelectionContext {
  workspaceId: string;
  workspaceGeneration: number;
  selectionGeneration: number;
}

/** What the platform tells a chat controller. */
export interface ChatControllerOptions {
  /**
   * Whether the user can see the app now. A run that finishes while they
   * cannot stays unread until the app is in the foreground again.
   */
  isVisible?: () => boolean;
  /** A message that starts a run is on its way to the server. */
  onRunSent?: (run: SentChatRun, request: Promise<unknown>) => void;
}

/** The run a message starts. */
export interface SentChatRun {
  /** null for a new chat, which gets its ID from the server. */
  sessionId: string | null;
  workspaceId: string;
  /** The chat's title, or a new chat's prompt. */
  title: string;
}

export interface SessionEvent {
  workspace_id: string;
  session_id: string;
}
type RootScopedSessionEvent = SessionEvent & { root_session_id?: string };

/** The newest messages of a chat being opened, requested with the session list. */
export interface TimelinePrefetch {
  sessionId: string;
  promise: Promise<HarnessTimeline>;
  abort: AbortController;
  /** A timeline load has taken the response over. */
  taken: boolean;
  /** `snapshotEvents` when it was requested. */
  events: number;
}

type Gate = HarnessPermissionRequest | HarnessQuestionRequest;

/** What a timeline response is authoritative for. */
interface GateScope {
  /** The response's session and the subtasks below it. */
  sessions: ReadonlySet<string>;
  /** Gates known when the request began. */
  knownGates: ReadonlySet<string>;
  /** Agent of a session, for gates that do not name theirs. */
  agentOf: (sessionId: string) => string | undefined;
}

/**
 * Replace the pending gates of `scope` that were known when the request began
 * with those of a timeline response, which is authoritative for exactly them.
 */
function syncTimelineGates<T extends Gate>(
  gates: Map<string, T>,
  incoming: readonly T[],
  scope: GateScope,
): void {
  for (const [id, request] of gates) {
    if (scope.sessions.has(request.session_id) && scope.knownGates.has(id))
      gates.delete(id);
  }
  for (const request of incoming) {
    if (!scope.sessions.has(request.session_id)) continue;
    gates.set(request.request_id, {
      ...request,
      agent_name:
        nonEmpty(request.agent_name) ?? scope.agentOf(request.session_id),
      status: "pending",
    });
  }
}

/** The lists of a snapshot; each keeps its copies until its items change. */
class SnapshotLists {
  readonly sessions = new SnapshotList(cloneSession);
  readonly lineage = new SnapshotList<HarnessSession>((session) =>
    this.sessions.copy(session),
  );
  readonly todos = new SnapshotList(cloneTodo);
  readonly steers = new SnapshotList<HarnessSteer>((steer) => ({ ...steer }));
  readonly scheduled = new SnapshotList(cloneScheduledMessage);
  readonly permissions = new SnapshotList<HarnessPermissionRequest>(
    (request) => ({ ...request }),
  );
  readonly questions = new SnapshotList(cloneQuestionRequest);
}

/** Shared state and bookkeeping of `ChatController`; see `chatController.ts`. */
export abstract class ChatStore {
  protected readonly listeners = new Set<() => void>();
  protected readonly detachRealtime: (() => void)[] = [];
  protected releaseWorkspace: (() => void) | null = null;
  protected disposed = false;

  protected sessions: HarnessSession[] = [];
  protected readonly messagesBySession = new Map<string, HarnessMessage[]>();
  protected readonly todosBySession = new Map<string, HarnessTodo[]>();
  protected readonly permissionsById = new Map<
    string,
    HarnessPermissionRequest
  >();
  protected readonly questionsById = new Map<string, HarnessQuestionRequest>();
  /** Queued steers and scheduled messages per session (server snapshots). */
  protected readonly steersBySession = new Map<string, HarnessSteer[]>();
  protected readonly scheduledBySession = new Map<
    string,
    HarnessScheduledMessage[]
  >();
  /** Bumped per snapshot so late responses never resurrect a newer state. */
  protected readonly steerRevisions = new Map<string, number>();
  protected readonly scheduledRevisions = new Map<string, number>();
  protected readonly timeline: ChatTimelineController<HarnessTimeline>;
  protected readonly sessionRevisions = new Map<string, number>();
  protected readonly sessionTombstones = new Set<string>();
  protected readonly ownedSessionIds = new Set<string>();
  /** Child ids explicitly announced by an owned parent, before list refresh commits them. */
  protected readonly trustedChildSessionIds = new Set<string>();
  protected readonly pendingSends = new Set<string>();
  /** The first prompt of a chat being created, shown until the chat exists. */
  protected pendingPrompt: {
    workspaceId: string;
    message: HarnessMessage;
  } | null = null;
  /** A prompt shown before it is sent (`previewPrompt`); sending takes it over. */
  protected preview: {
    workspaceGeneration: number;
    sessionId: string | null;
    message: HarnessMessage;
  } | null = null;
  protected readonly sendFlights = new Map<string, Promise<HarnessSession>>();
  protected readonly createFlights = new Map<string, Promise<HarnessSession>>();
  protected readonly readFlights = new Map<string, Promise<void>>();
  protected readonly unreadFlights = new Map<string, Promise<void>>();
  /**
   * The newest messages of a chat being opened, requested while the session
   * list loads; the first matching timeline load takes them over.
   */
  protected prefetched: TimelinePrefetch | null = null;
  /**
   * Realtime events that change state a timeline snapshot also carries. A
   * prefetched response older than one of them would overwrite it.
   */
  protected snapshotEvents = 0;

  protected workspaceId: string | null = null;
  protected activeSessionId: string | null = null;
  protected loading = false;
  protected error: string | null = null;
  protected connected: boolean;
  protected workspaceGeneration = 0;
  protected selectionGeneration = 0;
  protected navigationGeneration = 0;
  protected activeWorkspaceSessionsLoaded = false;
  protected sessionListGeneration = 0;
  protected sessionsFlight: {
    workspaceId: string;
    workspaceGeneration: number;
    promise: Promise<void>;
  } | null = null;
  private readonly copies = new SnapshotLists();
  protected snapshot: ChatControllerSnapshot;

  constructor(
    protected readonly client: OpenCuriaClient,
    protected readonly options: ChatControllerOptions = {},
  ) {
    this.timeline = new ChatTimelineController({
      load: (sessionId, range) => this.loadTimeline(sessionId, range),
      tailLimit: TAIL_MESSAGES,
      pageLimit: EARLIER_PAGE_MESSAGES,
      onChange: () => {
        this.publish();
      },
      loadDetail: (sessionId, partId) =>
        this.client.harness.getPart(sessionId, partId),
      read: (sessionId) => this.messagesBySession.get(sessionId),
      write: (sessionId, messages) =>
        this.messagesBySession.set(sessionId, freezeMessages(messages)),
      sessions: () => this.sessions,
      retainedSessionIds: () => this.retainedTranscriptSessionIds(),
      forget: (sessionId) => {
        this.forgetSession(sessionId);
      },
    });
    this.connected = client.realtime.isConnected;
    this.snapshot = this.buildSnapshot();
  }

  /** Stable snapshot getter suitable for `useSyncExternalStore`. */
  readonly getSnapshot = (): ChatControllerSnapshot => this.snapshot;

  /** Subscribe to snapshot replacements; the returned function is idempotent. */
  readonly subscribe = (listener: () => void): (() => void) => {
    if (this.disposed) return () => undefined;
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  protected buildSnapshot(): ChatControllerSnapshot {
    const activeSession =
      this.sessions.find((session) => session.id === this.activeSessionId) ??
      null;
    const descendantIds = new Set(
      activeSession
        ? collectDescendantSessionIds(activeSession.id, this.sessions)
        : [],
    );
    const inChat = (request: Gate) => descendantIds.has(request.session_id);
    const { copies } = this;
    return Object.freeze({
      sessions: copies.sessions.of(this.sessions),
      messages: this.snapshotMessages(),
      ...this.activeQueues(),
      permissions: copies.permissions.of(
        [...this.permissionsById.values()].filter(inChat),
      ),
      questions: copies.questions.of(
        [...this.questionsById.values()].filter(inChat),
      ),
      activeSessionId: this.activeSessionId,
      activeSession: activeSession && copies.sessions.copy(activeSession),
      activeSessionLineage: copies.lineage.of(
        activeSession
          ? collectAncestorSessions(activeSession.id, this.sessions)
          : [],
      ),
      workspaceId: this.workspaceId,
      loading: this.loading,
      partial: Boolean(
        this.activeSessionId && this.timeline.hasOlder(this.activeSessionId),
      ),
      error: this.error,
      connected: this.connected,
      busy: this.isBusy(activeSession),
    });
  }

  /** The open chat's messages, or the first prompt of a chat being created. */
  private snapshotMessages(): HarnessMessage[] {
    // Stored lists are frozen; an event of another session keeps this one.
    if (this.activeSessionId)
      return this.messagesBySession.get(this.activeSessionId) ?? EMPTY_MESSAGES;
    return this.pendingPrompt?.workspaceId === this.workspaceId
      ? freezeMessages([this.pendingPrompt.message])
      : EMPTY_MESSAGES;
  }

  /** Todos, queued steers and scheduled messages of the open chat. */
  private activeQueues(): Pick<
    ChatControllerSnapshot,
    "todos" | "steers" | "scheduled"
  > {
    const sessionId = this.activeSessionId;
    if (!sessionId)
      return {
        todos: EMPTY_TODOS,
        steers: EMPTY_STEERS,
        scheduled: EMPTY_SCHEDULED,
      };
    const { copies } = this;
    return {
      todos: copies.todos.of(this.todosBySession.get(sessionId) ?? EMPTY_TODOS),
      steers: copies.steers.of(
        this.steersBySession.get(sessionId) ?? EMPTY_STEERS,
      ),
      scheduled: copies.scheduled.of(
        this.scheduledBySession.get(sessionId) ?? EMPTY_SCHEDULED,
      ),
    };
  }

  /** A turn of the open chat (or of the chat being created) is running. */
  private isBusy(activeSession: HarnessSession | null): boolean {
    if (this.workspaceId && this.pendingSends.has(`new:${this.workspaceId}`))
      return true;
    return Boolean(
      this.activeSessionId &&
      (activeSession?.status === "busy" ||
        this.pendingSends.has(this.activeSessionId)),
    );
  }

  protected publish(): void {
    if (this.disposed) return;
    this.snapshot = this.buildSnapshot();
    for (const listener of [...this.listeners]) listener();
  }

  protected setError(error: unknown, fallback: string): void {
    if (this.disposed) return;
    this.error = errorMessage(error, fallback);
    this.publish();
  }

  protected clearError(): void {
    if (this.error !== null) {
      this.error = null;
      this.publish();
    }
  }

  /** Hide the current error, e.g. when the user dismisses its banner. */
  dismissError(): void {
    this.clearError();
  }

  protected setConnected(value: boolean): void {
    if (this.disposed || this.connected === value) return;
    this.connected = value;
    this.publish();
  }

  protected ownsEvent(event: SessionEvent): boolean {
    if (
      this.disposed ||
      !this.workspaceId ||
      event.workspace_id !== this.workspaceId
    )
      return false;
    const session = this.sessions.find((item) => item.id === event.session_id);
    // Child timelines can emit before the parent event publishes the child
    // session. Accept unknown in-workspace ids, but reject known out-of-scope ids.
    return !session
      ? this.trustedChildSessionIds.has(event.session_id) ||
          this.isTrustedDescendant(event.session_id)
      : session.workspace_id === this.workspaceId;
  }

  protected isTrustedDescendant(sessionId: string): boolean {
    let cursor = this.sessions.find((session) => session.id === sessionId);
    const seen = new Set<string>();
    while (cursor?.parent_id) {
      if (seen.has(cursor.id)) return false;
      seen.add(cursor.id);
      if (this.ownedSessionIds.has(cursor.parent_id)) return true;
      cursor = this.sessions.find(
        (session) => session.id === cursor?.parent_id,
      );
    }
    return false;
  }

  protected eventMayBelongToWorkspace(event: RootScopedSessionEvent): boolean {
    if (this.ownsEvent(event)) return true;
    if (
      this.disposed ||
      !this.workspaceId ||
      event.workspace_id !== this.workspaceId
    )
      return false;
    // During child-session creation, a gate can beat the refreshed session list.
    const rootId = event.root_session_id;
    return (
      Boolean(
        rootId &&
        this.sessions.some(
          (session) =>
            session.id === rootId && session.workspace_id === this.workspaceId,
        ),
      ) ||
      this.trustedChildSessionIds.has(event.session_id) ||
      this.isTrustedDescendant(event.session_id)
    );
  }

  protected captureSelection(): SelectionContext | null {
    if (!this.workspaceId) return null;
    return {
      workspaceId: this.workspaceId,
      workspaceGeneration: this.workspaceGeneration,
      selectionGeneration: this.selectionGeneration,
    };
  }

  /** The selection, which exists whenever a workspace is open. */
  protected requireSelection(): SelectionContext {
    const context = this.captureSelection();
    if (!context) throw new Error("Open a workspace first");
    return context;
  }

  /** No other workspace was opened since `scope` and the controller lives. */
  protected workspaceIsCurrent(
    scope: Pick<SelectionContext, "workspaceGeneration"> | null,
  ): boolean {
    return (
      !this.disposed && scope?.workspaceGeneration === this.workspaceGeneration
    );
  }

  protected selectionIsCurrent(
    context: SelectionContext,
    sessionId?: string,
  ): boolean {
    if (
      this.disposed ||
      this.workspaceId !== context.workspaceId ||
      this.workspaceGeneration !== context.workspaceGeneration ||
      this.selectionGeneration !== context.selectionGeneration
    )
      return false;
    if (sessionId && this.activeSessionId !== sessionId) {
      return collectDescendantSessionIds(
        this.activeSessionId ?? "",
        this.sessions,
      ).includes(sessionId);
    }
    return true;
  }

  protected bumpSessionRevision(sessionId: string): void {
    this.sessionRevisions.set(
      sessionId,
      (this.sessionRevisions.get(sessionId) ?? 0) + 1,
    );
  }

  protected upsertSession(session: HarnessSession): void {
    if (
      !this.workspaceId ||
      session.workspace_id !== this.workspaceId ||
      this.disposed
    )
      return;
    const index = this.sessions.findIndex((item) => item.id === session.id);
    this.sessions =
      index < 0
        ? [session, ...this.sessions]
        : this.sessions.map((item, at) => (at === index ? session : item));
    this.ownedSessionIds.add(session.id);
    this.sessionTombstones.delete(session.id);
    this.bumpSessionRevision(session.id);
    this.publish();
  }

  protected replaceSessions(
    incoming: HarnessSession[],
    requestRevisions: Map<string, number>,
  ): void {
    if (this.disposed || !this.workspaceId) return;
    const previous = this.sessions;
    const changedDuringRequest = (id: string) =>
      (this.sessionRevisions.get(id) ?? 0) > (requestRevisions.get(id) ?? 0);
    const next = this.mergeServerSessions(
      incoming,
      previous,
      changedDuringRequest,
    );
    // Preserve sessions created or otherwise updated locally after this list request began.
    const listed = new Set(next.map((session) => session.id));
    for (const current of previous) {
      if (listed.has(current.id) || this.sessionTombstones.has(current.id))
        continue;
      if (changedDuringRequest(current.id)) next.push(current);
    }
    this.commitSessionList(previous, next);
  }

  /** The server's sessions of this workspace; local changes made meanwhile win. */
  private mergeServerSessions(
    incoming: HarnessSession[],
    previous: HarnessSession[],
    changedDuringRequest: (id: string) => boolean,
  ): HarnessSession[] {
    const next: HarnessSession[] = [];
    for (const serverSession of incoming) {
      if (
        serverSession.workspace_id !== this.workspaceId ||
        this.sessionTombstones.has(serverSession.id)
      )
        continue;
      this.ownedSessionIds.add(serverSession.id);
      const current = previous.find((item) => item.id === serverSession.id);
      next.push(
        changedDuringRequest(serverSession.id) && current
          ? { ...serverSession, ...current }
          : serverSession,
      );
    }
    return next;
  }

  /** Take the new list over and forget whatever left it. */
  private commitSessionList(
    previous: HarnessSession[],
    next: HarnessSession[],
  ): void {
    this.sessions = next;
    const ids = new Set(next.map((session) => session.id));
    for (const childId of [...this.trustedChildSessionIds]) {
      if (ids.has(childId)) this.trustedChildSessionIds.delete(childId);
    }
    for (const previousSession of previous) {
      if (!ids.has(previousSession.id)) {
        this.forgetSession(previousSession.id);
        this.ownedSessionIds.delete(previousSession.id);
      }
    }
    if (this.activeSessionId && !ids.has(this.activeSessionId)) {
      this.activeSessionId = null;
      this.selectionGeneration += 1;
    }
    this.activeWorkspaceSessionsLoaded = true;
    this.publish();
  }

  protected forgetSession(sessionId: string): void {
    this.messagesBySession.delete(sessionId);
    this.todosBySession.delete(sessionId);
    this.steersBySession.delete(sessionId);
    this.scheduledBySession.delete(sessionId);
    this.steerRevisions.delete(sessionId);
    this.scheduledRevisions.delete(sessionId);
    this.timeline.forget(sessionId);
    this.readFlights.delete(sessionId);
    this.unreadFlights.delete(sessionId);
    this.sendFlights.delete(sessionId);
    this.pendingSends.delete(sessionId);
    for (const [id, request] of this.permissionsById) {
      if (request.session_id === sessionId) this.permissionsById.delete(id);
    }
    for (const [id, request] of this.questionsById) {
      if (request.session_id === sessionId) this.questionsById.delete(id);
    }
  }

  protected loadTimeline(
    sessionId: string,
    range?: TimelineRange,
  ): Promise<HarnessTimeline> {
    const prefetched = this.prefetched;
    if (
      prefetched?.sessionId === sessionId &&
      !prefetched.taken &&
      // Baselines for live state are taken now; an event since the request
      // would be overwritten by the older response.
      prefetched.events === this.snapshotEvents &&
      range?.limit === TAIL_MESSAGES &&
      range.since === undefined &&
      range.before === undefined
    ) {
      prefetched.taken = true;
      return prefetched.promise;
    }
    return this.client.harness.timeline(sessionId, undefined, range);
  }

  /** Load a transcript with its todos, gates and queues. */
  protected async fetchTimeline(
    sessionId: string,
    context: SelectionContext,
    refreshAfterExisting = false,
  ): Promise<void> {
    try {
      await this.timeline.fetch(sessionId, {
        context: `${String(context.workspaceGeneration)}:${String(context.selectionGeneration)}`,
        refreshAfterExisting,
        isCurrent: () =>
          this.selectionIsCurrent(context, sessionId) &&
          this.sessions.some(
            (session) =>
              session.id === sessionId &&
              session.workspace_id === context.workspaceId,
          ),
        prepare: () => {
          const knownGates = new Set([
            ...this.permissionsById.keys(),
            ...this.questionsById.keys(),
          ]);
          const steerRevision = this.steerRevisions.get(sessionId) ?? 0;
          const scheduledRevision = this.scheduledRevisions.get(sessionId) ?? 0;
          const todosBefore = this.todosBySession.get(sessionId);
          return (snapshot) => {
            // Socket snapshots that landed during the request are newer.
            if (steerRevision === (this.steerRevisions.get(sessionId) ?? 0))
              this.setSteers(sessionId, snapshot.steers);
            if (
              scheduledRevision ===
              (this.scheduledRevisions.get(sessionId) ?? 0)
            )
              this.setScheduled(sessionId, snapshot.scheduled_messages);
            if (todosBefore === this.todosBySession.get(sessionId))
              this.todosBySession.set(sessionId, snapshot.todos.map(cloneTodo));
            this.applyTimelineGates(sessionId, snapshot, knownGates);
          };
        },
      });
    } catch (error) {
      this.setError(error, "Failed to load conversation");
      throw error;
    }
  }

  private applyTimelineGates(
    sessionId: string,
    timeline: HarnessTimeline,
    knownGates: Set<string>,
  ): void {
    // A timeline response lists the gates of its session and of the subtasks
    // below it. Never wipe a concurrently pending gate from a parent or sibling.
    const scope: GateScope = {
      sessions: new Set(collectDescendantSessionIds(sessionId, this.sessions)),
      knownGates,
      agentOf: (id) => this.sessions.find((item) => item.id === id)?.agent_name,
    };
    syncTimelineGates(this.permissionsById, timeline.permissions, scope);
    syncTimelineGates(this.questionsById, timeline.questions, scope);
    this.publish();
  }

  protected isInActiveLineage(sessionId: string): boolean {
    return Boolean(
      this.activeSessionId &&
      collectDescendantSessionIds(this.activeSessionId, this.sessions).includes(
        sessionId,
      ),
    );
  }

  /** Replace a session's steer queue (snapshot semantics). */
  protected setSteers(sessionId: string, steers: HarnessSteer[]): void {
    this.steerRevisions.set(
      sessionId,
      (this.steerRevisions.get(sessionId) ?? 0) + 1,
    );
    if (steers.length) this.steersBySession.set(sessionId, [...steers]);
    else this.steersBySession.delete(sessionId);
    this.publish();
  }

  /** Replace a session's scheduled messages (snapshot semantics). */
  protected setScheduled(
    sessionId: string,
    messages: HarnessScheduledMessage[],
  ): void {
    this.scheduledRevisions.set(
      sessionId,
      (this.scheduledRevisions.get(sessionId) ?? 0) + 1,
    );
    if (messages.length)
      this.scheduledBySession.set(
        sessionId,
        [...messages].sort(
          (a, b) => Date.parse(a.send_at) - Date.parse(b.send_at),
        ),
      );
    else this.scheduledBySession.delete(sessionId);
    this.publish();
  }

  /** This client is sending or creating a turn for the session right now. */
  protected turnRequestInFlight(sessionId: string): boolean {
    return (
      this.pendingSends.has(sessionId) ||
      Boolean(
        this.workspaceId && this.pendingSends.has(`new:${this.workspaceId}`),
      )
    );
  }

  protected replaceSession(sessionId: string, updated: HarnessSession): void {
    const index = this.sessions.findIndex(
      (session) => session.id === sessionId,
    );
    if (index < 0) return;
    this.sessions = this.sessions.map((session, at) =>
      at === index ? updated : session,
    );
  }

  protected selectSession(sessionId: string | null): void {
    if (this.activeSessionId === sessionId) return;
    if (this.activeSessionId) this.touchTranscript(this.activeSessionId);
    this.activeSessionId = sessionId;
    this.selectionGeneration += 1;
    if (sessionId) this.touchTranscript(sessionId);
    this.publish();
  }

  protected touchTranscript(sessionId: string, recalculate = false): void {
    this.timeline.touch(sessionId, recalculate);
  }

  /** Selected and gated sessions; the timeline owns the policy. */
  protected retainedTranscriptSessionIds(): (string | null)[] {
    return [
      this.activeSessionId,
      ...[...this.permissionsById.values(), ...this.questionsById.values()].map(
        (gate) => gate.session_id,
      ),
    ];
  }

  protected trimInactiveTranscripts(): void {
    this.timeline.trim();
  }

  protected assertLive(): void {
    if (this.disposed) throw new Error("Chat controller has been disposed");
  }

  /** Release realtime room/listeners and invalidate any in-flight work. */
  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.workspaceGeneration += 1;
    this.selectionGeneration += 1;
    this.releaseWorkspace?.();
    this.releaseWorkspace = null;
    for (const detach of this.detachRealtime.splice(0)) detach();
    this.listeners.clear();
    this.timeline.clear();
    this.steersBySession.clear();
    this.scheduledBySession.clear();
    this.trustedChildSessionIds.clear();
    this.sendFlights.clear();
    this.createFlights.clear();
    this.readFlights.clear();
    this.unreadFlights.clear();
  }
}
