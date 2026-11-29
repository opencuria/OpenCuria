/**
 * Framework-neutral owner for one mobile harness chat view.
 *
 * `subscribe` and `getSnapshot` follow React's `useSyncExternalStore` contract:
 * snapshots are referentially stable until the controller publishes a change.
 * Stream updates copy only the affected message and its parts, so a previous
 * snapshot is never mutated and unrelated transcript rows retain their identity.
 */

import { ApiRequestError } from "@opencuria/client/api";
import { type OpenCuriaClient } from "@opencuria/client/client";
import type {
  HarnessId,
  HarnessMessage,
  HarnessPart,
  HarnessPermissionRequest,
  HarnessPermissionResponse,
  HarnessQuestionRequest,
  HarnessScheduledMessage,
  HarnessScheduledMessagesEvent,
  HarnessSession,
  HarnessSessionMode,
  HarnessSteer,
  HarnessSteerQueueEvent,
  HarnessTodo,
  HarnessPartUpdatedEvent,
  HarnessSessionStatusEvent,
  HarnessSubtaskFinishedEvent,
  HarnessSubtaskStartedEvent,
  HarnessTodoUpdatedEvent,
  HarnessPermissionResolvedEvent,
  HarnessQuestionResolvedEvent,
} from "@opencuria/chat-core/harness";
import {
  applyPartDeltaImmutable,
  applySubtaskFinished,
  applySubtaskStarted,
  applyTodoUpdate,
  ensureBusyAssistant,
  hasDeliveredSteer,
  routeAssistantMessage,
} from "@opencuria/chat-core/harnessReducer";
import { sortHarnessParts } from "@opencuria/chat-core/harnessSnapshots";
import { shouldMarkViewedSessionRead } from "@opencuria/chat-core/harnessReadState";
import { collectAncestorSessions, collectDescendantSessionIds } from "@opencuria/chat-core/harnessSubtaskActivity";
import { assertHarnessSessionSelection } from "@opencuria/chat-core/harnessModels";
import { createOptimisticPrompt, withoutOptimisticPrompt } from "@opencuria/chat-core/optimisticPrompts";
import { ChatTimelineController, type TimelineRange } from "@opencuria/chat-core/chatTimelineController";
import type { HarnessTimeline } from "@opencuria/client/types/harness";

const EMPTY_MESSAGES = Object.freeze([]) as unknown as HarnessMessage[];

/** Messages a chat opens with; the rest is added in front afterwards. */
const TAIL_MESSAGES = 30;
/** Pause before older messages are added, so the list can place the newest. */
const EARLIER_DELAY_MS = 300;
/** Messages per page while the earlier ones load. */
const EARLIER_PAGE_MESSAGES = 100;
/** Realtime events whose state a timeline snapshot also carries. */
const SNAPSHOT_EVENTS = [
  "harness.part_updated",
  "harness.todo_updated",
  "harness.subtask_started",
  "harness.subtask_finished",
  "harness.session_status",
  "harness.permission_required",
  "harness.permission_resolved",
  "harness.question_required",
  "harness.question_resolved",
  "harness.steer_queue",
  "harness.scheduled_messages",
] as const;

/** Options used when creating a conversation or sending/editing a turn. */
export interface ChatRunOptions {
  harnessId?: HarnessId;
  mode?: HarnessSessionMode;
  model?: string;
  reasoningEffort?: string;
  skillIds?: string[];
}

/** Immutable-by-convention view consumed by React's `useSyncExternalStore`. */
export interface ChatControllerSnapshot {
  sessions: HarnessSession[];
  /** Transcript of `activeSessionId`, ordered as persisted by chat-core. */
  messages: HarnessMessage[];
  todos: HarnessTodo[];
  /** Pending gates for the active session and its descendants. */
  permissions: HarnessPermissionRequest[];
  questions: HarnessQuestionRequest[];
  /** Messages queued for the active session's running turn (FIFO). */
  steers: HarnessSteer[];
  /** Messages scheduled for the active session, earliest first. */
  scheduled: HarnessScheduledMessage[];
  activeSessionId: string | null;
  activeSession: HarnessSession | null;
  /** Root-to-active-session breadcrumb, inclusive. */
  activeSessionLineage: HarnessSession[];
  workspaceId: string | null;
  loading: boolean;
  /** Only the newest messages of the open chat are loaded so far. */
  partial?: boolean;
  error: string | null;
  connected: boolean;
  /** The active session is running, or its send/create request is in flight. */
  busy: boolean;
}

interface SelectionContext {
  workspaceId: string;
  workspaceGeneration: number;
  selectionGeneration: number;
}

interface TodoFlight extends SelectionContext {
  promise: Promise<void>;
  revision: number;
}

type SessionEvent = { workspace_id: string; session_id: string };
type RootScopedSessionEvent = SessionEvent & { root_session_id?: string };
type PermissionEvent = SessionEvent & {
  root_session_id?: string;
  request_id?: string;
  tool: string;
  pattern: string;
  title: string;
  call_id?: string;
  decision?: string;
  remember?: string;
  agent_name?: string;
};
type QuestionEvent = SessionEvent & {
  root_session_id?: string;
  request_id: string;
  questions: HarnessQuestionRequest["questions"];
  call_id?: string;
  status?: string;
  agent_name?: string;
};

function errorMessage(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback;
}

function clonePart(part: HarnessPart): HarnessPart {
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

function cloneMessage(message: HarnessMessage): HarnessMessage {
  return {
    ...message,
    ...(message.skill_ids ? { skill_ids: [...message.skill_ids] } : {}),
    parts: message.parts.map(clonePart),
  };
}

function freezeTree<T>(value: T): T {
  if (!value || typeof value !== "object" || Object.isFrozen(value))
    return value;
  for (const child of Object.values(value as Record<string, unknown>))
    freezeTree(child);
  return Object.freeze(value);
}

function freezeMessages(messages: HarnessMessage[]): HarnessMessage[] {
  for (const message of messages) freezeTree(message);
  return Object.freeze(messages) as HarnessMessage[];
}

function cloneSession(session: HarnessSession): HarnessSession {
  return {
    ...session,
    tokens: { ...session.tokens },
    ...(session.skill_ids ? { skill_ids: [...session.skill_ids] } : {}),
  };
}

function cloneTodo(todo: HarnessTodo): HarnessTodo {
  return { ...todo };
}

function cloneScheduledMessage(
  message: HarnessScheduledMessage,
): HarnessScheduledMessage {
  return {
    ...message,
    ...(message.skill_ids ? { skill_ids: [...message.skill_ids] } : {}),
  };
}

function cloneQuestionRequest(
  request: HarnessQuestionRequest,
): HarnessQuestionRequest {
  return {
    ...request,
    questions: request.questions.map((question) => ({
      ...question,
      ...(question.options
        ? { options: question.options.map((option) => ({ ...option })) }
        : {}),
    })),
  };
}

/**
 * Stateful harness controller bound to an authenticated shared client.
 * The parent owns workspace navigation, auth, and native foreground events.
 */
export class ChatController {
  private readonly listeners = new Set<() => void>();
  private readonly detachRealtime: Array<() => void> = [];
  private releaseWorkspace: (() => void) | null = null;
  private disposed = false;

  private sessions: HarnessSession[] = [];
  private readonly messagesBySession = new Map<string, HarnessMessage[]>();
  private readonly todosBySession = new Map<string, HarnessTodo[]>();
  private readonly permissionsById = new Map<
    string,
    HarnessPermissionRequest
  >();
  private readonly questionsById = new Map<string, HarnessQuestionRequest>();
  /** Queued steers and scheduled messages per session (server snapshots). */
  private readonly steersBySession = new Map<string, HarnessSteer[]>();
  private readonly scheduledBySession = new Map<
    string,
    HarnessScheduledMessage[]
  >();
  /** Bumped per snapshot so late responses never resurrect a newer state. */
  private readonly steerRevisions = new Map<string, number>();
  private readonly scheduledRevisions = new Map<string, number>();
  private readonly timeline: ChatTimelineController<HarnessTimeline>;
  private readonly todoFlights = new Map<string, TodoFlight>();
  private readonly sessionRevisions = new Map<string, number>();
  private readonly sessionTombstones = new Set<string>();
  private readonly ownedSessionIds = new Set<string>();
  /** Child ids explicitly announced by an owned parent, before list refresh commits them. */
  private readonly trustedChildSessionIds = new Set<string>();
  private readonly pendingSends = new Set<string>();
  /** The first prompt of a chat being created, shown until the chat exists. */
  private pendingPrompt: {
    workspaceId: string;
    message: HarnessMessage;
  } | null = null;
  /** A prompt shown before it is sent (`previewPrompt`); sending takes it over. */
  private preview: {
    workspaceGeneration: number;
    sessionId: string | null;
    message: HarnessMessage;
  } | null = null;
  private readonly sendFlights = new Map<string, Promise<HarnessSession>>();
  private readonly createFlights = new Map<string, Promise<HarnessSession>>();
  private readonly readFlights = new Map<string, Promise<void>>();
  private readonly unreadFlights = new Map<string, Promise<void>>();
  private readonly dismissedNotices = new Map<string, string>();
  /**
   * The newest messages of a chat being opened, requested while the session
   * list loads; the first matching timeline load takes them over.
   */
  private prefetched: {
    sessionId: string;
    promise: Promise<HarnessTimeline>;
    abort: AbortController;
    /** A timeline load has taken the response over. */
    taken: boolean;
    /** `snapshotEvents` when it was requested. */
    events: number;
  } | null = null;
  /**
   * Realtime events that change state a timeline snapshot also carries. A
   * prefetched response older than one of them would overwrite it.
   */
  private snapshotEvents = 0;
  private readonly todoRevisions = new Map<string, number>();

  private workspaceId: string | null = null;
  private activeSessionId: string | null = null;
  private loading = false;
  private error: string | null = null;
  private connected: boolean;
  private workspaceGeneration = 0;
  private selectionGeneration = 0;
  private navigationGeneration = 0;
  private activeWorkspaceSessionsLoaded = false;
  private sessionListGeneration = 0;
  private sessionsFlight: {
    workspaceId: string;
    workspaceGeneration: number;
    promise: Promise<void>;
  } | null = null;
  private snapshot: ChatControllerSnapshot;

  constructor(private readonly client: OpenCuriaClient) {
    this.timeline = new ChatTimelineController({
      load: (sessionId, range) => this.loadTimeline(sessionId, range),
      tailLimit: TAIL_MESSAGES,
      pageLimit: EARLIER_PAGE_MESSAGES,
      onChange: () => this.publish(),
      loadDetail: (sessionId, partId) =>
        this.client.harness.getPart(sessionId, partId),
      read: (sessionId) => this.messagesBySession.get(sessionId),
      write: (sessionId, messages) =>
        this.messagesBySession.set(sessionId, freezeMessages(messages)),
      sessions: () => this.sessions,
      retainedSessionIds: () => this.retainedTranscriptSessionIds(),
      forget: (sessionId) => this.forgetSession(sessionId),
    });
    this.connected = client.realtime.isConnected;
    this.snapshot = this.buildSnapshot();
    this.bindRealtime();
  }

  /** Stable snapshot getter suitable for `useSyncExternalStore`. */
  readonly getSnapshot = (): ChatControllerSnapshot => this.snapshot;

  /** Subscribe to snapshot replacements; the returned function is idempotent. */
  readonly subscribe = (listener: () => void): (() => void) => {
    if (this.disposed) return () => undefined;
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  private buildSnapshot(): ChatControllerSnapshot {
    const activeSession =
      this.sessions.find((session) => session.id === this.activeSessionId) ??
      null;
    const lineage = activeSession
      ? freezeTree(
          collectAncestorSessions(activeSession.id, this.sessions).map(
            cloneSession,
          ),
        )
      : [];
    const descendantIds = activeSession
      ? new Set(collectDescendantSessionIds(activeSession.id, this.sessions))
      : new Set<string>();
    return Object.freeze({
      sessions: freezeTree(this.sessions.map(cloneSession)),
      messages: this.activeSessionId
        ? freezeMessages([
            ...(this.messagesBySession.get(this.activeSessionId) ??
              EMPTY_MESSAGES),
          ])
        : this.pendingPrompt?.workspaceId === this.workspaceId
          ? freezeMessages([this.pendingPrompt.message])
          : EMPTY_MESSAGES,
      todos: this.activeSessionId
        ? freezeTree(
            (this.todosBySession.get(this.activeSessionId) ?? EMPTY_TODOS).map(
              cloneTodo,
            ),
          )
        : EMPTY_TODOS,
      permissions: freezeTree(
        [...this.permissionsById.values()]
          .filter((request) => descendantIds.has(request.session_id))
          .map((request) => ({ ...request })),
      ),
      questions: freezeTree(
        [...this.questionsById.values()]
          .filter((request) => descendantIds.has(request.session_id))
          .map(cloneQuestionRequest),
      ),
      steers: this.activeSessionId
        ? freezeTree(
            (this.steersBySession.get(this.activeSessionId) ?? []).map(
              (steer) => ({ ...steer }),
            ),
          )
        : EMPTY_STEERS,
      scheduled: this.activeSessionId
        ? freezeTree(
            (this.scheduledBySession.get(this.activeSessionId) ?? []).map(
              cloneScheduledMessage,
            ),
          )
        : EMPTY_SCHEDULED,
      activeSessionId: this.activeSessionId,
      activeSession: activeSession
        ? freezeTree(cloneSession(activeSession))
        : null,
      activeSessionLineage: lineage,
      workspaceId: this.workspaceId,
      loading: this.loading,
      partial: Boolean(
        this.activeSessionId && this.timeline.hasOlder(this.activeSessionId),
      ),
      error: this.error,
      connected: this.connected,
      busy: Boolean(
        (this.workspaceId &&
          this.pendingSends.has(`new:${this.workspaceId}`)) ||
        (this.activeSessionId &&
          (activeSession?.status === "busy" ||
            this.pendingSends.has(this.activeSessionId))),
      ),
    });
  }

  private publish(): void {
    if (this.disposed) return;
    this.snapshot = this.buildSnapshot();
    for (const listener of [...this.listeners]) listener();
  }

  private setError(error: unknown, fallback: string): void {
    if (this.disposed) return;
    this.error = errorMessage(error, fallback);
    this.publish();
  }

  private clearError(): void {
    if (this.error !== null) {
      this.error = null;
      this.publish();
    }
  }

  /** Hide the current error, e.g. when the user dismisses its banner. */
  dismissError(): void {
    this.clearError();
  }

  private bindRealtime(): void {
    const on = this.client.realtime.on.bind(this.client.realtime);
    this.detachRealtime.push(
      on("connect", () => this.setConnected(true)),
      on("disconnect", () => this.setConnected(false)),
      this.client.realtime.onReconnect(() => {
        void this.refresh().catch(() => undefined);
      }),
      on("harness.part_updated", (event) => this.onPartUpdated(event)),
      on("harness.todo_updated", (event) => this.onTodoUpdated(event)),
      on("harness.subtask_started", (event) => this.onSubtaskStarted(event)),
      on("harness.subtask_finished", (event) => this.onSubtaskFinished(event)),
      on("harness.session_status", (event) => this.onSessionStatus(event)),
      on("harness.permission_required", (event) =>
        this.onPermissionRequired(event),
      ),
      on("harness.permission_resolved", (event) =>
        this.onPermissionResolved(event),
      ),
      on("harness.question_required", (event) =>
        this.onQuestionRequired(event),
      ),
      on("harness.question_resolved", (event) =>
        this.onQuestionResolved(event),
      ),
      on("harness.steer_queue", (event) => this.onSteerQueue(event)),
      on("harness.scheduled_messages", (event) =>
        this.onScheduledMessages(event),
      ),
      on("harness.conversations_changed", (event) => {
        if (event.workspace_id === this.workspaceId)
          void this.refresh().catch(() => undefined);
      }),
      ...SNAPSHOT_EVENTS.map((name) =>
        on(name, () => {
          this.snapshotEvents += 1;
        }),
      ),
    );
  }

  private setConnected(value: boolean): void {
    if (this.disposed || this.connected === value) return;
    this.connected = value;
    this.publish();
  }

  private ownsEvent(event: SessionEvent): boolean {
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

  private isTrustedDescendant(sessionId: string): boolean {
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

  private eventMayBelongToWorkspace(event: RootScopedSessionEvent): boolean {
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

  private captureSelection(): SelectionContext | null {
    if (!this.workspaceId) return null;
    return {
      workspaceId: this.workspaceId,
      workspaceGeneration: this.workspaceGeneration,
      selectionGeneration: this.selectionGeneration,
    };
  }

  private selectionIsCurrent(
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

  private bumpSessionRevision(sessionId: string): void {
    this.sessionRevisions.set(
      sessionId,
      (this.sessionRevisions.get(sessionId) ?? 0) + 1,
    );
  }

  private upsertSession(session: HarnessSession): void {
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

  private replaceSessions(
    incoming: HarnessSession[],
    requestRevisions: Map<string, number>,
  ): void {
    if (this.disposed || !this.workspaceId) return;
    const previous = this.sessions;
    const next: HarnessSession[] = [];
    const seen = new Set<string>();
    for (const serverSession of incoming) {
      if (
        serverSession.workspace_id !== this.workspaceId ||
        this.sessionTombstones.has(serverSession.id)
      )
        continue;
      seen.add(serverSession.id);
      this.ownedSessionIds.add(serverSession.id);
      const current = previous.find((item) => item.id === serverSession.id);
      const changedDuringRequest =
        (this.sessionRevisions.get(serverSession.id) ?? 0) >
        (requestRevisions.get(serverSession.id) ?? 0);
      next.push(
        changedDuringRequest && current
          ? { ...serverSession, ...current }
          : serverSession,
      );
    }
    // Preserve sessions created or otherwise updated locally after this list request began.
    for (const current of previous) {
      if (seen.has(current.id) || this.sessionTombstones.has(current.id))
        continue;
      if (
        (this.sessionRevisions.get(current.id) ?? 0) >
        (requestRevisions.get(current.id) ?? 0)
      ) {
        next.push(current);
      } else {
        this.forgetSession(current.id);
        this.ownedSessionIds.delete(current.id);
      }
    }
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

  private forgetSession(sessionId: string): void {
    this.messagesBySession.delete(sessionId);
    this.todosBySession.delete(sessionId);
    this.steersBySession.delete(sessionId);
    this.scheduledBySession.delete(sessionId);
    this.steerRevisions.delete(sessionId);
    this.scheduledRevisions.delete(sessionId);
    this.timeline.forget(sessionId);
    this.todoRevisions.set(
      sessionId,
      (this.todoRevisions.get(sessionId) ?? 0) + 1,
    );
    this.todoFlights.delete(sessionId);
    for (const key of this.readFlights.keys()) {
      if (key === sessionId) this.readFlights.delete(key);
    }
    for (const key of this.unreadFlights.keys()) {
      if (key === sessionId) this.unreadFlights.delete(key);
    }
    for (const key of this.sendFlights.keys()) {
      if (key === sessionId) this.sendFlights.delete(key);
    }
    this.pendingSends.delete(sessionId);
    for (const [id, request] of this.permissionsById) {
      if (request.session_id === sessionId) this.permissionsById.delete(id);
    }
    for (const [id, request] of this.questionsById) {
      if (request.session_id === sessionId) this.questionsById.delete(id);
    }
  }

  private loadTimeline(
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

  /** Load workspace session summaries and optionally open one session. */
  async openWorkspace(workspaceId: string, sessionId?: string): Promise<void> {
    const navigation = ++this.navigationGeneration;
    // The chat does not wait for the session list: both requests travel
    // together and the chat is shown as soon as the list is there too.
    let prefetch: NonNullable<ChatController["prefetched"]> | null = null;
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

  private async loadWorkspace(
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
      this.todoFlights.clear();
      this.sendFlights.clear();
      this.createFlights.clear();
      this.readFlights.clear();
      this.unreadFlights.clear();
      this.sessionRevisions.clear();
      this.sessionTombstones.clear();
      this.ownedSessionIds.clear();
      this.todoRevisions.clear();
      this.pendingSends.clear();
      this.pendingPrompt = null;
      this.preview = null;
      this.dismissedNotices.clear();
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
      const withTodos = await this.fetchTimeline(sessionId, context);
      if (!withTodos) await this.fetchTodos(sessionId, context);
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
  private loadRest(sessionId: string, context: SelectionContext): void {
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
      const [withTodos] = await Promise.all(
        lineageIds.map((id) => this.fetchTimeline(id, context, true)),
      );
      if (!withTodos) await this.fetchTodos(activeSessionId, context, true);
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

  /** Create a new server conversation and seed its user row after POST success. */
  create(
    prompt: string,
    options: ChatRunOptions = {},
  ): Promise<HarnessSession> {
    this.assertLive();
    const workspaceId = this.workspaceId;
    if (!workspaceId)
      return Promise.reject(
        new Error("Open a workspace before creating a chat"),
      );
    if (!prompt.trim())
      return Promise.reject(new Error("Prompt cannot be empty"));
    const existing = this.createFlights.get(workspaceId);
    if (existing) return existing;
    const workspaceGeneration = this.workspaceGeneration;
    const mode = options.mode ?? "build";
    const harnessId = options.harnessId ?? "native";
    const flight = this.performCreate(
      workspaceId,
      workspaceGeneration,
      prompt,
      {
        ...options,
        mode,
        harnessId,
      },
    ).finally(() => {
      if (this.createFlights.get(workspaceId) === flight)
        this.createFlights.delete(workspaceId);
    });
    this.createFlights.set(workspaceId, flight);
    return flight;
  }

  private async performCreate(
    workspaceId: string,
    workspaceGeneration: number,
    prompt: string,
    options: ChatRunOptions & {
      mode: HarnessSessionMode;
      harnessId: HarnessId;
    },
  ): Promise<HarnessSession> {
    // The new chat shows its prompt while the server creates it.
    const optimistic =
      this.takePreview(null, prompt) ??
      freezeTree(
        createOptimisticPrompt({
          sessionId: "",
          content: prompt,
          skillIds: options.skillIds,
          harnessId: options.harnessId,
        }),
      );
    this.pendingPrompt = { workspaceId, message: optimistic };
    this.pendingSends.add(`new:${workspaceId}`);
    this.publish();
    try {
      const session = await this.client.harness.createSession(workspaceId, {
        prompt,
        mode: options.mode,
        agent_name: options.mode,
        model: options.model ?? "",
        reasoning_effort: options.reasoningEffort ?? "",
        skill_ids: options.skillIds ?? [],
        harness_id: options.harnessId,
      });
      if (
        this.disposed ||
        this.workspaceId !== workspaceId ||
        this.workspaceGeneration !== workspaceGeneration
      ) {
        return session;
      }
      this.upsertSession(session);
      this.selectSession(session.id);
      // The same row moves into the chat; its echo inherits the render key.
      this.messagesBySession.set(
        session.id,
        freezeMessages([
          {
            ...optimistic,
            session_id: session.id,
            harness_id: session.harness_id,
          },
        ]),
      );
      this.clearPendingPrompt(optimistic.id);
      this.touchTranscript(session.id, true);
      this.publish();
      const context = this.captureSelection()!;
      try {
        await Promise.all([
          ...collectDescendantSessionIds(session.id, this.sessions).map((id) =>
            this.fetchTimeline(id, context),
          ),
          this.fetchTodos(session.id, context),
        ]);
      } catch (error) {
        if (this.selectionIsCurrent(context)) {
          this.setError(
            error,
            "Chat was created but its transcript could not be refreshed",
          );
        }
      }
      return session;
    } catch (error) {
      if (!this.disposed && this.workspaceGeneration === workspaceGeneration) {
        this.setError(error, "Failed to create chat");
      }
      throw error;
    } finally {
      this.clearPendingPrompt(optimistic.id);
      this.pendingSends.delete(`new:${workspaceId}`);
      this.publish();
    }
  }

  /**
   * Show a prompt before it can be sent, e.g. while its attachments upload.
   * `send` takes the row over with the final text; the returned function takes
   * it back when sending is given up, and does nothing once it was sent.
   */
  previewPrompt(text: string, options: ChatRunOptions = {}): () => void {
    this.assertLive();
    const workspaceId = this.workspaceId;
    if (!workspaceId || !text.trim()) return () => undefined;
    const sessionId = this.activeSessionId;
    const session = this.sessions.find((row) => row.id === sessionId);
    const message = freezeTree(
      createOptimisticPrompt({
        sessionId: sessionId ?? "",
        content: text,
        skillIds: options.skillIds,
        harnessId: session?.harness_id ?? options.harnessId,
      }),
    );
    if (sessionId) {
      this.messagesBySession.set(
        sessionId,
        freezeMessages([
          ...(this.messagesBySession.get(sessionId) ?? EMPTY_MESSAGES),
          message,
        ]),
      );
      this.touchTranscript(sessionId);
    } else {
      this.pendingPrompt = { workspaceId, message };
    }
    this.preview = {
      workspaceGeneration: this.workspaceGeneration,
      sessionId,
      message,
    };
    this.publish();
    return () => {
      if (this.disposed || this.preview?.message.id !== message.id) return;
      this.preview = null;
      if (sessionId) this.dropOptimisticPrompt(sessionId, message.id);
      else this.clearPendingPrompt(message.id);
      this.publish();
    };
  }

  /** The previewed row for this send, now with its final text. */
  private takePreview(
    sessionId: string | null,
    prompt: string,
  ): HarnessMessage | null {
    const preview = this.preview;
    if (
      !preview ||
      preview.sessionId !== sessionId ||
      preview.workspaceGeneration !== this.workspaceGeneration
    )
      return null;
    this.preview = null;
    return freezeTree({ ...preview.message, content: prompt.trim() });
  }

  private clearPendingPrompt(promptId: string): void {
    if (this.pendingPrompt?.message.id === promptId) this.pendingPrompt = null;
  }

  /** A prompt the server rejected leaves the transcript. */
  private dropOptimisticPrompt(sessionId: string, promptId: string): void {
    const current = this.messagesBySession.get(sessionId);
    if (!current) return;
    const next = withoutOptimisticPrompt(current, promptId);
    if (next !== current)
      this.messagesBySession.set(sessionId, freezeMessages(next));
  }

  /** Send to the selected session, creating one when the composer is in new-chat mode. */
  send(prompt: string, options: ChatRunOptions = {}): Promise<HarnessSession> {
    this.assertLive();
    if (!prompt.trim())
      return Promise.reject(new Error("Prompt cannot be empty"));
    const sessionId = this.activeSessionId;
    if (!sessionId) return this.create(prompt, options);
    const existing = this.sendFlights.get(sessionId);
    if (existing) return existing;
    const workspaceGeneration = this.workspaceGeneration;
    const workspaceId = this.workspaceId;
    if (!workspaceId)
      return Promise.reject(
        new Error("Open a workspace before sending a message"),
      );
    const flight = this.performSend(
      sessionId,
      workspaceId,
      workspaceGeneration,
      prompt,
      options,
    ).finally(() => {
      if (this.sendFlights.get(sessionId) === flight)
        this.sendFlights.delete(sessionId);
    });
    this.sendFlights.set(sessionId, flight);
    return flight;
  }

  private async performSend(
    sessionId: string,
    workspaceId: string,
    workspaceGeneration: number,
    prompt: string,
    options: ChatRunOptions,
  ): Promise<HarnessSession> {
    const session = this.sessions.find((row) => row.id === sessionId);
    if (!session) throw new Error("The active session no longer exists");
    assertHarnessSessionSelection(session, options);
    // The prompt shows at once. The send endpoint persists it before
    // returning; the snapshot fetched then hands the row over to the server's
    // copy (never to an identical older prompt).
    const previewed = this.takePreview(sessionId, prompt);
    const optimistic =
      previewed ??
      freezeTree(
        createOptimisticPrompt({
          sessionId,
          content: prompt,
          skillIds: options.skillIds,
          harnessId: session.harness_id,
        }),
      );
    const shown = this.messagesBySession.get(sessionId) ?? EMPTY_MESSAGES;
    this.messagesBySession.set(
      sessionId,
      freezeMessages(
        previewed
          ? shown.map((row) => (row.id === previewed.id ? previewed : row))
          : [...shown, optimistic],
      ),
    );
    this.touchTranscript(sessionId);
    this.pendingSends.add(sessionId);
    this.publish();
    try {
      const updated = await this.client.harness.send(sessionId, {
        prompt,
        mode: options.mode,
        model: options.model,
        reasoning_effort: options.reasoningEffort,
        skill_ids: options.skillIds,
      });
      if (
        this.disposed ||
        this.workspaceId !== workspaceId ||
        this.workspaceGeneration !== workspaceGeneration
      ) {
        return updated;
      }
      this.upsertSession(updated);
      const reconcile = this.captureSelection();
      if (reconcile && this.activeSessionId === sessionId) {
        try {
          await this.fetchTimeline(sessionId, reconcile);
        } catch (error) {
          if (this.selectionIsCurrent(reconcile)) {
            this.setError(error, "Message sent but transcript refresh failed");
          }
        }
      }
      return updated;
    } catch (error) {
      if (!this.disposed && this.workspaceGeneration === workspaceGeneration) {
        // The composer gets the text back; the bubble must not stay.
        this.dropOptimisticPrompt(sessionId, optimistic.id);
        this.setError(error, "Failed to send message");
      }
      throw error;
    } finally {
      this.pendingSends.delete(sessionId);
      if (!this.disposed) this.publish();
    }
  }

  /** Stop the selected session's current run. */
  async abort(
    sessionId = this.activeSessionId,
  ): Promise<HarnessSession | null> {
    if (!sessionId) return null;
    const context = this.captureSelection();
    if (!context) return null;
    try {
      const updated = await this.client.harness.abort(sessionId);
      if (
        this.workspaceGeneration !== context.workspaceGeneration ||
        this.disposed
      )
        return updated;
      this.upsertSession(updated);
      if (updated.status === "idle" && this.isInActiveLineage(sessionId)) {
        await this.refreshTimelineAfterIdle(
          sessionId,
          this.captureSelection()!,
        );
      }
      return updated;
    } catch (error) {
      if (this.selectionIsCurrent(context))
        this.setError(error, "Failed to stop the run");
      throw error;
    }
  }

  /**
   * Stop the running turn. The server drops queued steers on stop; their
   * texts (unless delivered meanwhile) are returned for the composer.
   */
  async stop(sessionId = this.activeSessionId): Promise<string[]> {
    if (!sessionId) return [];
    const queued = [...(this.steersBySession.get(sessionId) ?? [])];
    const updated = await this.abort(sessionId);
    if (!updated || this.disposed) return [];
    if (this.steersBySession.has(sessionId)) this.setSteers(sessionId, []);
    const messages = this.messagesBySession.get(sessionId) ?? [];
    return queued
      .filter((steer) => !hasDeliveredSteer(messages, steer.id))
      .map((steer) => steer.content);
  }

  /**
   * Send a message into the running turn ("steering"). The server queues it
   * for the turn's next step; when the run already ended it is sent as a
   * regular turn with `options` instead.
   */
  async steer(prompt: string, options: ChatRunOptions = {}): Promise<void> {
    this.assertLive();
    if (!prompt.trim()) throw new Error("Prompt cannot be empty");
    const sessionId = this.activeSessionId;
    const context = this.captureSelection();
    if (!sessionId || !context)
      throw new Error("Open a running chat before steering it");
    const revision = this.steerRevisions.get(sessionId) ?? 0;
    try {
      const steer = await this.client.harness.steer(sessionId, prompt);
      const queue = this.steersBySession.get(sessionId) ?? [];
      // The socket snapshot normally lands first; only fill the gap.
      if (
        this.selectionIsCurrent(context) &&
        revision === (this.steerRevisions.get(sessionId) ?? 0) &&
        !queue.some((item) => item.id === steer.id) &&
        !hasDeliveredSteer(
          this.messagesBySession.get(sessionId) ?? [],
          steer.id,
        )
      )
        this.setSteers(sessionId, [...queue, steer]);
    } catch (error) {
      if (
        error instanceof ApiRequestError &&
        error.status === 409 &&
        error.code === "no_active_run"
      ) {
        await this.send(prompt, options);
        return;
      }
      if (this.selectionIsCurrent(context))
        this.setError(error, "Failed to send message");
      throw error;
    }
  }

  /** Withdraw a queued steer; its text, or `null` once it was delivered. */
  async withdrawSteer(
    steerId: string,
    sessionId = this.activeSessionId,
  ): Promise<string | null> {
    if (!sessionId) return null;
    const drop = () => {
      const queue = this.steersBySession.get(sessionId) ?? [];
      if (queue.some((item) => item.id === steerId))
        this.setSteers(
          sessionId,
          queue.filter((item) => item.id !== steerId),
        );
    };
    try {
      const steer = await this.client.harness.withdraw(sessionId, steerId);
      drop();
      return steer.content;
    } catch (error) {
      if (error instanceof ApiRequestError && error.status === 404) {
        drop();
        return null;
      }
      throw error;
    }
  }

  /** Schedule a message for the open chat; it is sent at `sendAt`. */
  async schedule(
    prompt: string,
    sendAt: Date,
    options: ChatRunOptions = {},
  ): Promise<HarnessScheduledMessage> {
    this.assertLive();
    if (!prompt.trim()) throw new Error("Prompt cannot be empty");
    const sessionId = this.activeSessionId;
    const context = this.captureSelection();
    if (!sessionId || !context)
      throw new Error("Open a chat before scheduling a message");
    const session = this.sessions.find((row) => row.id === sessionId);
    if (session) assertHarnessSessionSelection(session, options);
    const revision = this.scheduledRevisions.get(sessionId) ?? 0;
    const message = await this.client.harness.scheduleMessage(sessionId, {
      prompt,
      send_at: sendAt.toISOString(),
      mode: options.mode,
      model: options.model,
      reasoning_effort: options.reasoningEffort,
      skill_ids: options.skillIds,
    });
    const scheduled = this.scheduledBySession.get(sessionId) ?? [];
    if (
      this.selectionIsCurrent(context) &&
      revision === (this.scheduledRevisions.get(sessionId) ?? 0) &&
      !scheduled.some((item) => item.id === message.id)
    )
      this.setScheduled(sessionId, [...scheduled, message]);
    return message;
  }

  /** Move a scheduled message to another time (a failed one is retried then). */
  async reschedule(
    messageId: string,
    sendAt: Date,
    sessionId = this.activeSessionId,
  ): Promise<void> {
    if (!sessionId) return;
    const updated = await this.client.harness.rescheduleMessage(
      sessionId,
      messageId,
      sendAt.toISOString(),
    );
    const scheduled = this.scheduledBySession.get(sessionId) ?? [];
    if (scheduled.some((item) => item.id === messageId))
      this.setScheduled(
        sessionId,
        scheduled.map((item) => (item.id === messageId ? updated : item)),
      );
  }

  /** Withdraw a scheduled message, e.g. to edit it; `null` once it is gone. */
  async withdrawScheduled(
    messageId: string,
    sessionId = this.activeSessionId,
  ): Promise<HarnessScheduledMessage | null> {
    if (!sessionId) return null;
    const drop = () => {
      const scheduled = this.scheduledBySession.get(sessionId) ?? [];
      if (scheduled.some((item) => item.id === messageId))
        this.setScheduled(
          sessionId,
          scheduled.filter((item) => item.id !== messageId),
        );
    };
    try {
      const message = await this.client.harness.withdrawScheduledMessage(
        sessionId,
        messageId,
      );
      drop();
      return message;
    } catch (error) {
      if (error instanceof ApiRequestError && error.status === 404) {
        drop();
        return null;
      }
      throw error;
    }
  }

  /**
   * Send a scheduled message now. A refused delivery keeps the message with
   * its reason (published by the server) and rejects.
   */
  async sendScheduledNow(
    messageId: string,
    sessionId = this.activeSessionId,
  ): Promise<void> {
    if (!sessionId) return;
    const context = this.captureSelection();
    const updated = await this.client.harness.sendScheduledMessage(
      sessionId,
      messageId,
    );
    if (!context || !this.selectionIsCurrent(context)) return;
    this.upsertSession(updated);
    if (this.activeSessionId === sessionId)
      await this.fetchTimeline(sessionId, context, true).catch(() => undefined);
  }

  /**
   * Rerun from an edited prompt. The new text shows at once in the prompt's
   * bubble and the replaced turns leave (the shared timeline owns both); a
   * rejected edit restores them.
   */
  async edit(
    messageId: string,
    prompt: string,
    options: ChatRunOptions = {},
    sessionId = this.activeSessionId,
  ): Promise<HarnessSession> {
    if (!sessionId) throw new Error("There is no active session to edit");
    if (!prompt.trim()) throw new Error("Prompt cannot be empty");
    const context = this.captureSelection();
    if (!context) throw new Error("Open a workspace before editing a message");
    const session = this.sessions.find((row) => row.id === sessionId);
    if (session) assertHarnessSessionSelection(session, options);
    const details = this.editOptions(options);
    // Like a send: the composer shows a turn on its way, and the run it
    // starts is not an unknown one to load.
    this.pendingSends.add(sessionId);
    try {
      const request = this.timeline.edit(
        sessionId,
        messageId,
        { content: prompt, skillIds: options.skillIds },
        () =>
          this.client.harness.edit(sessionId, messageId, {
            prompt,
            mode: details.mode,
            model: details.model,
            reasoning_effort: details.reasoning_effort,
            skill_ids: details.skill_ids,
          }),
      );
      this.publish();
      const updated = await request;
      if (this.selectionIsCurrent(context)) {
        this.upsertSession(updated);
        await this.fetchTimeline(sessionId, context).catch((error) => {
          this.setError(
            error,
            "Message was edited but transcript refresh failed",
          );
        });
      }
      return updated;
    } catch (error) {
      if (this.selectionIsCurrent(context))
        this.setError(error, "Failed to edit message");
      throw error;
    } finally {
      this.pendingSends.delete(sessionId);
      this.publish();
    }
  }

  /** Copy through an assistant answer, or the full session, without starting a run. */
  async fork(
    afterMessageId?: string,
    sessionId = this.activeSessionId,
  ): Promise<HarnessSession | null> {
    if (!sessionId) return null;
    const context = this.captureSelection();
    if (!context) return null;
    try {
      const forked = await this.client.harness.fork(
        sessionId,
        afterMessageId ? { message_id: afterMessageId } : {},
      );
      if (
        this.disposed ||
        this.workspaceGeneration !== context.workspaceGeneration ||
        this.workspaceId !== context.workspaceId
      ) {
        return forked;
      }
      this.upsertSession(forked);
      this.selectSession(forked.id);
      const nextContext = this.captureSelection()!;
      try {
        await Promise.all([
          ...collectDescendantSessionIds(forked.id, this.sessions).map((id) =>
            this.fetchTimeline(id, nextContext),
          ),
          this.fetchTodos(forked.id, nextContext),
        ]);
      } catch (error) {
        if (this.selectionIsCurrent(nextContext))
          this.setError(
            error,
            "Conversation was forked but could not be loaded",
          );
      }
      return forked;
    } catch (error) {
      if (this.selectionIsCurrent(context))
        this.setError(error, "Failed to fork conversation");
      throw error;
    }
  }

  private editOptions(options: ChatRunOptions): {
    mode: HarnessSessionMode | "";
    model: string;
    reasoning_effort: string;
    skill_ids: string[];
  } {
    return {
      mode: options.mode ?? "",
      model: options.model ?? "",
      reasoning_effort: options.reasoningEffort ?? "",
      skill_ids: options.skillIds ?? [],
    };
  }

  /** Rename a conversation. */
  async rename(sessionId: string, title: string): Promise<HarnessSession> {
    const context = this.captureSelection();
    if (!context) throw new Error("Open a workspace before renaming a session");
    try {
      const updated = await this.client.harness.rename(sessionId, title);
      if (
        this.workspaceGeneration === context.workspaceGeneration &&
        !this.disposed
      )
        this.upsertSession(updated);
      return updated;
    } catch (error) {
      if (this.selectionIsCurrent(context))
        this.setError(error, "Failed to rename session");
      throw error;
    }
  }

  /** Delete a conversation and its cached transcript/gates. */
  async delete(sessionId: string): Promise<void> {
    const context = this.captureSelection();
    if (!context) throw new Error("Open a workspace before deleting a session");
    try {
      await this.client.harness.deleteSession(sessionId);
      if (
        this.disposed ||
        this.workspaceGeneration !== context.workspaceGeneration
      )
        return;
      this.sessionTombstones.add(sessionId);
      this.ownedSessionIds.delete(sessionId);
      this.trustedChildSessionIds.delete(sessionId);
      this.bumpSessionRevision(sessionId);
      this.sessions = this.sessions.filter(
        (session) => session.id !== sessionId,
      );
      this.forgetSession(sessionId);
      if (this.activeSessionId === sessionId) {
        this.activeSessionId = null;
        this.selectionGeneration += 1;
      }
      for (const childId of [...this.ownedSessionIds]) {
        if (this.sessions.some((session) => session.id === childId)) continue;
        this.ownedSessionIds.delete(childId);
      }
      this.publish();
    } catch (error) {
      if (this.selectionIsCurrent(context))
        this.setError(error, "Failed to delete session");
      throw error;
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
    const context = this.captureSelection();
    if (session?.manual_unread && !force) return;
    const before = session
      ? { unread: session.unread, manual_unread: session.manual_unread }
      : null;
    if (session) {
      this.replaceSession(sessionId, {
        ...session,
        unread: false,
        manual_unread: force ? false : session.manual_unread,
      });
      this.bumpSessionRevision(sessionId);
      this.publish();
    }
    const flight = (async () => {
      try {
        await this.client.harness.markRead(sessionId);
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
      if (this.readFlights.get(sessionId) === flight)
        this.readFlights.delete(sessionId);
    });
    this.readFlights.set(sessionId, flight);
    return flight;
  }

  /** Set the persistent manual-unread marker. */
  async markUnread(sessionId = this.activeSessionId): Promise<void> {
    if (!sessionId) return;
    const existing = this.unreadFlights.get(sessionId);
    if (existing) return existing;
    const session = this.sessions.find((item) => item.id === sessionId);
    const context = this.captureSelection();
    const before = session
      ? { unread: session.unread, manual_unread: session.manual_unread }
      : null;
    if (session) {
      this.replaceSession(sessionId, {
        ...session,
        unread: true,
        manual_unread: true,
      });
      this.bumpSessionRevision(sessionId);
      this.publish();
    }
    const flight = (async () => {
      try {
        await this.client.harness.markUnread(sessionId);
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
      if (this.unreadFlights.get(sessionId) === flight)
        this.unreadFlights.delete(sessionId);
    });
    this.unreadFlights.set(sessionId, flight);
    return flight;
  }

  private maybeMarkRead(sessionId: string): void {
    const session = this.sessions.find((item) => item.id === sessionId);
    if (shouldMarkViewedSessionRead(session))
      void this.markRead(sessionId).catch(() => undefined);
  }

  /** Dismiss the selected session's error/abort notice for one message. */
  async dismissNotice(
    messageId: string,
    sessionId = this.activeSessionId,
  ): Promise<void> {
    if (!sessionId) return;
    const messages = this.messagesBySession.get(sessionId);
    const messageIndex =
      messages?.findIndex((message) => message.id === messageId) ?? -1;
    const previous =
      messageIndex >= 0
        ? messages?.[messageIndex]?.notice_dismissed_at
        : undefined;
    const noticeKey = `${sessionId}:${messageId}`;
    this.dismissedNotices.set(noticeKey, new Date().toISOString());
    if (messageIndex >= 0 && messages) {
      const next = [...messages];
      const row = cloneMessage(messages[messageIndex]!);
      row.notice_dismissed_at = new Date().toISOString();
      next[messageIndex] = row;
      this.messagesBySession.set(sessionId, freezeMessages(next));
      this.publish();
    }
    if (messageId.startsWith("local-")) return;
    const context = this.captureSelection();
    try {
      await this.client.harness.dismissNotice(sessionId, messageId);
    } catch (error) {
      this.dismissedNotices.delete(noticeKey);
      const currentMessages = this.messagesBySession.get(sessionId);
      const index =
        currentMessages?.findIndex((message) => message.id === messageId) ?? -1;
      if (index >= 0 && currentMessages) {
        const next = [...currentMessages];
        const row = cloneMessage(currentMessages[index]!);
        row.notice_dismissed_at = previous ?? null;
        next[index] = row;
        this.messagesBySession.set(sessionId, freezeMessages(next));
        if (context && this.selectionIsCurrent(context)) this.publish();
      }
      if (context && this.selectionIsCurrent(context))
        this.setError(error, "Failed to dismiss notice");
      throw error;
    }
  }

  /** Resolve a permission request by id; its owner session is in the DTO. */
  async resolvePermission(
    requestId: string,
    response: HarnessPermissionResponse,
  ): Promise<void> {
    const request = this.permissionsById.get(requestId);
    if (!request) return;
    const context = this.captureSelection();
    try {
      const result = (await this.client.harness.resolvePermission(
        request.session_id,
        request,
        response,
      )) as { decision?: string } | undefined;
      if (
        this.disposed ||
        !context ||
        this.workspaceGeneration !== context.workspaceGeneration
      )
        return;
      this.permissionsById.delete(requestId);
      if (result?.decision) void result.decision;
      this.publish();
    } catch (error) {
      if (context && this.selectionIsCurrent(context))
        this.setError(error, "Failed to resolve permission");
      throw error;
    }
  }

  /** Submit or reject a pending question request. */
  async resolveQuestion(
    requestId: string,
    answers: string[],
    reject = false,
  ): Promise<void> {
    const request = this.questionsById.get(requestId);
    if (!request) return;
    const context = this.captureSelection();
    try {
      await this.client.harness.resolveQuestion(
        request.session_id,
        requestId,
        answers,
        reject,
      );
      if (
        this.disposed ||
        !context ||
        this.workspaceGeneration !== context.workspaceGeneration
      )
        return;
      this.questionsById.delete(requestId);
      this.publish();
    } catch (error) {
      if (context && this.selectionIsCurrent(context))
        this.setError(error, "Failed to resolve question");
      throw error;
    }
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
        context: `${context.workspaceGeneration}:${context.selectionGeneration}`,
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

  /** Load a transcript; true when the response also carried the todos. */
  private async fetchTimeline(
    sessionId: string,
    context: SelectionContext,
    refreshAfterExisting = false,
  ): Promise<boolean> {
    let withTodos = false;
    try {
      await this.timeline.fetch(sessionId, {
        context: `${context.workspaceGeneration}:${context.selectionGeneration}`,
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
            if (
              snapshot.steers &&
              steerRevision === (this.steerRevisions.get(sessionId) ?? 0)
            )
              this.setSteers(sessionId, snapshot.steers);
            if (
              snapshot.scheduled_messages &&
              scheduledRevision ===
                (this.scheduledRevisions.get(sessionId) ?? 0)
            )
              this.setScheduled(sessionId, snapshot.scheduled_messages);
            if (snapshot.todos) {
              withTodos = true;
              if (todosBefore === this.todosBySession.get(sessionId))
                this.todosBySession.set(
                  sessionId,
                  snapshot.todos.map(cloneTodo),
                );
            }
            this.applyTimelineGates(sessionId, snapshot, knownGates);
          };
        },
      });
    } catch (error) {
      this.setError(error, "Failed to load conversation");
      throw error;
    }
    return withTodos;
  }

  private applyTimelineGates(
    sessionId: string,
    timeline: HarnessTimeline,
    knownGates: Set<string>,
  ): void {
    const session = this.sessions.find((item) => item.id === sessionId);
    // A timeline response lists the gates of its session and of the subtasks
    // below it, and is authoritative for exactly those. Never wipe a
    // concurrently pending gate from a parent or sibling.
    const scope = new Set(
      collectDescendantSessionIds(sessionId, this.sessions),
    );
    for (const [id, request] of this.permissionsById) {
      if (scope.has(request.session_id) && knownGates.has(id))
        this.permissionsById.delete(id);
    }
    for (const request of timeline.permissions) {
      if (scope.has(request.session_id)) {
        const owner =
          request.session_id === sessionId
            ? session
            : this.sessions.find((item) => item.id === request.session_id);
        const enriched = request.agent_name
          ? request
          : { ...request, agent_name: owner?.agent_name };
        this.permissionsById.set(request.request_id, {
          ...enriched,
          status: "pending",
        });
      }
    }
    for (const [id, request] of this.questionsById) {
      if (scope.has(request.session_id) && knownGates.has(id))
        this.questionsById.delete(id);
    }
    for (const request of timeline.questions) {
      if (scope.has(request.session_id)) {
        const owner =
          request.session_id === sessionId
            ? session
            : this.sessions.find((item) => item.id === request.session_id);
        const enriched = request.agent_name
          ? request
          : { ...request, agent_name: owner?.agent_name };
        this.questionsById.set(request.request_id, {
          ...enriched,
          status: "pending",
        });
      }
    }
    this.publish();
  }

  private async fetchTodos(
    sessionId: string,
    context: SelectionContext,
    refreshAfterExisting = false,
  ): Promise<void> {
    const existing = this.todoFlights.get(sessionId);
    if (
      existing &&
      existing.workspaceGeneration === context.workspaceGeneration &&
      existing.selectionGeneration === context.selectionGeneration
    ) {
      if (!refreshAfterExisting) return existing.promise;
      await existing.promise.catch(() => undefined);
      if (!this.selectionIsCurrent(context, sessionId)) return;
      return this.fetchTodos(sessionId, context);
    }
    if (!this.selectionIsCurrent(context, sessionId)) return;
    const revision = (this.todoRevisions.get(sessionId) ?? 0) + 1;
    this.todoRevisions.set(sessionId, revision);
    const flight: TodoFlight = {
      ...context,
      revision,
      promise: Promise.resolve(),
    };
    flight.promise = (async () => {
      try {
        // The authenticated API client owns generic REST requests; match the
        // server endpoint used by the shared web harness service.
        const todos = await this.client.api.get<HarnessTodo[]>(
          `/harness/sessions/${encodeURIComponent(sessionId)}/todos`,
        );
        if (
          !this.selectionIsCurrent(context, sessionId) ||
          this.todoRevisions.get(sessionId) !== revision
        )
          return;
        this.todosBySession.set(sessionId, todos.map(cloneTodo));
        this.publish();
      } catch (error) {
        if (
          this.selectionIsCurrent(context, sessionId) &&
          this.todoRevisions.get(sessionId) === revision
        ) {
          this.setError(error, "Failed to load todos");
          throw error;
        }
      }
    })().finally(() => {
      if (this.todoFlights.get(sessionId) === flight)
        this.todoFlights.delete(sessionId);
      this.trimInactiveTranscripts();
    });
    this.todoFlights.set(sessionId, flight);
    return flight.promise;
  }

  private async refreshTimelineAfterIdle(
    sessionId: string,
    context: SelectionContext,
  ): Promise<void> {
    await this.fetchTimeline(sessionId, context, true);
  }

  private async refreshTodosAfterIdle(
    sessionId: string,
    context: SelectionContext,
  ): Promise<void> {
    const ongoing = this.todoFlights.get(sessionId);
    if (ongoing) await ongoing.promise.catch(() => undefined);
    if (!this.selectionIsCurrent(context, sessionId)) return;
    await this.fetchTodos(sessionId, context);
  }

  private isInActiveLineage(sessionId: string): boolean {
    return Boolean(
      this.activeSessionId &&
      collectDescendantSessionIds(this.activeSessionId, this.sessions).includes(
        sessionId,
      ),
    );
  }

  /** Find/create an event message in a copied messages array. */
  private prepareEventMessages(
    sessionId: string,
    messageId?: string,
  ): HarnessMessage[] {
    const current = this.messagesBySession.get(sessionId) ?? [];
    const next = [...current];
    const index = messageId
      ? current.findIndex((message) => message.id === messageId)
      : current.findIndex(
          (message, at) =>
            at === current.length - 1 &&
            message.role === "assistant" &&
            message.completed_at == null,
        );
    if (index >= 0) next[index] = cloneMessage(current[index]!);
    else if (!messageId) {
      const prior = current[current.length - 1];
      if (prior?.role === "assistant" && prior.completed_at != null) {
        const latest = cloneMessage(prior);
        next[next.length - 1] = latest;
      }
    }
    return next;
  }

  private commitEventMessages(
    sessionId: string,
    messages: HarnessMessage[],
  ): void {
    this.messagesBySession.set(sessionId, freezeMessages(messages));
    this.touchTranscript(sessionId);
    this.publish();
  }

  /** A late event of a turn an edit replaced; it must not bring it back. */
  private replacedTurn(sessionId: string, messageId?: string): boolean {
    return this.timeline.isDiscarded(sessionId, messageId);
  }

  private onPartUpdated(data: HarnessPartUpdatedEvent): void {
    if (
      !this.ownsEvent(data) ||
      this.replacedTurn(data.session_id, data.message_id)
    )
      return;
    const current = this.messagesBySession.get(data.session_id) ?? [];
    const matching = current.find((message) => message.id === data.message_id);
    if (
      matching &&
      (matching.role !== "assistant" || matching.completed_at != null)
    )
      return;
    const messages = applyPartDeltaImmutable(
      current,
      data.session_id,
      data.delta,
      {
        step: data.step,
        partId: data.part_id,
        partPosition: data.part_position,
        messageId: data.message_id,
      },
    );
    const session = this.sessions.find((item) => item.id === data.session_id);
    const assistant = messages.find(
      (message) => message.id === data.message_id,
    );
    if (assistant?.role === "assistant" && assistant.completed_at == null) {
      if (!assistant.model && session?.model) assistant.model = session.model;
      if (!assistant.reasoning_effort && session?.reasoning_effort)
        assistant.reasoning_effort = session.reasoning_effort;
    }
    this.commitEventMessages(data.session_id, messages);
    if (data.delta.compaction && this.isInActiveLineage(data.session_id)) {
      const context = this.captureSelection();
      if (context)
        void this.fetchTimeline(data.session_id, context, true).catch(
          () => undefined,
        );
    }
  }

  private onTodoUpdated(event: HarnessTodoUpdatedEvent): void {
    if (!this.ownsEvent(event)) return;
    const current = this.todosBySession.get(event.session_id) ?? [];
    this.todosBySession.set(
      event.session_id,
      applyTodoUpdate(current, { todos: event.todos }).map(cloneTodo),
    );
    this.publish();
  }

  private onSubtaskStarted(event: HarnessSubtaskStartedEvent): void {
    if (
      !this.ownsEvent(event) ||
      this.replacedTurn(event.session_id, event.message_id)
    )
      return;
    const messages = this.prepareEventMessages(
      event.session_id,
      event.message_id,
    );
    const message = messages.find((row) => row.id === event.message_id);
    const target =
      message?.role === "assistant"
        ? message
        : routeAssistantMessage(messages, event.session_id, event.message_id);
    applySubtaskStarted(target, event.session_id, {
      ...event,
      workspace_id: this.workspaceId ?? event.workspace_id,
    });
    target.parts = sortHarnessParts(target.parts);
    const session = this.sessions.find((item) => item.id === event.session_id);
    if (!target.model && session?.model) target.model = session.model;
    if (!target.reasoning_effort && session?.reasoning_effort)
      target.reasoning_effort = session.reasoning_effort;
    this.commitEventMessages(event.session_id, messages);
    if (event.child_session_id) {
      this.trustedChildSessionIds.add(event.child_session_id);
      const shouldLoadChild = this.isInActiveLineage(event.session_id);
      void this.refresh()
        .then(() => {
          const context = this.captureSelection();
          if (
            shouldLoadChild &&
            context &&
            this.isInActiveLineage(event.session_id) &&
            this.sessions.some(
              (session) => session.id === event.child_session_id,
            )
          ) {
            return this.fetchTimeline(event.child_session_id!, context);
          }
        })
        .catch(() => undefined);
    }
  }

  private onSubtaskFinished(event: HarnessSubtaskFinishedEvent): void {
    if (
      !this.ownsEvent(event) ||
      this.replacedTurn(event.session_id, event.message_id)
    )
      return;
    const messages = this.prepareEventMessages(
      event.session_id,
      event.message_id,
    );
    const message = messages.find((row) => row.id === event.message_id);
    if (
      !message ||
      message.role !== "assistant" ||
      message.completed_at != null
    )
      return;
    applySubtaskFinished(message, {
      ...event,
      workspace_id: this.workspaceId ?? event.workspace_id,
    });
    this.commitEventMessages(event.session_id, messages);
  }

  private onSessionStatus(event: HarnessSessionStatusEvent): void {
    // The stopped run's late "idle" must not end the edit's new run.
    if (
      !this.ownsEvent(event) ||
      this.replacedTurn(event.session_id, event.message_id)
    )
      return;
    const session = this.sessions.find((item) => item.id === event.session_id);
    if (session) {
      const next = {
        ...session,
        status: event.status,
        ...(event.model ? { model: event.model } : {}),
        ...(event.reasoning_effort !== undefined
          ? { reasoning_effort: event.reasoning_effort }
          : {}),
        ...(!session.manual_unread && event.status === "busy"
          ? { unread: false }
          : {}),
      };
      this.replaceSession(event.session_id, next);
      this.bumpSessionRevision(event.session_id);
    }
    if (event.status === "busy") {
      if (event.message_id) {
        const messages = this.prepareEventMessages(
          event.session_id,
          event.message_id,
        );
        const unknownTurn = Boolean(
          event.user_message_id &&
          !messages.some((message) => message.id === event.user_message_id) &&
          !this.turnRequestInFlight(event.session_id),
        );
        ensureBusyAssistant(
          messages,
          event.session_id,
          event.message_id,
          event.user_message_id,
        );
        if (unknownTurn && this.isInActiveLineage(event.session_id)) {
          // A run this client did not ask for (a steer follow-up, a scheduled
          // message, another device) brings a user message to load.
          const context = this.captureSelection();
          if (context)
            void this.fetchTimeline(event.session_id, context, true).catch(
              () => undefined,
            );
        }
        const target = messages.find(
          (message) => message.id === event.message_id,
        );
        if (target && target.role === "assistant") {
          if (event.model) target.model = event.model;
          else if (!target.model && session?.model)
            target.model = session.model;
          if (event.reasoning_effort !== undefined)
            target.reasoning_effort = event.reasoning_effort;
          else if (!target.reasoning_effort && session?.reasoning_effort)
            target.reasoning_effort = session.reasoning_effort;
        }
        this.messagesBySession.set(event.session_id, freezeMessages(messages));
        this.touchTranscript(event.session_id);
      }
      this.publish();
      return;
    }

    if (event.status === "idle") {
      const messages = this.prepareEventMessages(
        event.session_id,
        event.message_id,
      );
      const target = event.message_id
        ? messages.find((message) => message.id === event.message_id)
        : [...messages]
            .reverse()
            .find(
              (message) =>
                message.role === "assistant" && message.completed_at == null,
            );
      if (target?.role === "assistant" && target.completed_at == null)
        target.completed_at = new Date().toISOString();
      this.messagesBySession.set(event.session_id, freezeMessages(messages));
      this.touchTranscript(event.session_id, true);
      const latest = this.sessions.find((item) => item.id === event.session_id);
      if (latest && !latest.manual_unread) {
        this.replaceSession(event.session_id, { ...latest, unread: true });
        this.bumpSessionRevision(event.session_id);
      }
      this.publish();
      const context = this.captureSelection();
      if (context && this.isInActiveLineage(event.session_id)) {
        void this.refreshTimelineAfterIdle(event.session_id, context).catch(
          () => undefined,
        );
        void this.refreshTodosAfterIdle(event.session_id, context).catch(
          () => undefined,
        );
      }
      if (
        this.activeSessionId === event.session_id &&
        latest &&
        !latest.manual_unread
      ) {
        this.maybeMarkRead(event.session_id);
      }
      return;
    }
    this.publish();
  }

  private onSteerQueue(event: HarnessSteerQueueEvent): void {
    if (!this.ownsEvent(event)) return;
    this.setSteers(event.session_id, event.steers ?? []);
  }

  private onScheduledMessages(event: HarnessScheduledMessagesEvent): void {
    if (!this.ownsEvent(event)) return;
    this.setScheduled(event.session_id, event.messages ?? []);
  }

  /** Replace a session's steer queue (snapshot semantics). */
  private setSteers(sessionId: string, steers: HarnessSteer[]): void {
    this.steerRevisions.set(
      sessionId,
      (this.steerRevisions.get(sessionId) ?? 0) + 1,
    );
    if (steers.length) this.steersBySession.set(sessionId, [...steers]);
    else this.steersBySession.delete(sessionId);
    this.publish();
  }

  /** Replace a session's scheduled messages (snapshot semantics). */
  private setScheduled(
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
  private turnRequestInFlight(sessionId: string): boolean {
    return (
      this.pendingSends.has(sessionId) ||
      Boolean(
        this.workspaceId && this.pendingSends.has(`new:${this.workspaceId}`),
      )
    );
  }

  private onPermissionRequired(event: PermissionEvent): void {
    if (!this.eventMayBelongToWorkspace(event) || !event.request_id) return;
    if (event.decision) {
      this.permissionsById.delete(event.request_id);
      this.publish();
      return;
    }
    const session = this.sessions.find((item) => item.id === event.session_id);
    this.permissionsById.set(event.request_id, {
      request_id: event.request_id,
      session_id: event.session_id,
      workspace_id: event.workspace_id,
      tool: event.tool,
      pattern: event.pattern,
      title: event.title,
      call_id: event.call_id,
      status: "pending",
      agent_name: event.agent_name ?? session?.agent_name,
    });
    this.publish();
  }

  private onPermissionResolved(event: HarnessPermissionResolvedEvent): void {
    if (!this.eventMayBelongToWorkspace(event)) return;
    this.permissionsById.delete(event.request_id);
    this.publish();
  }

  private onQuestionRequired(event: QuestionEvent): void {
    if (!this.eventMayBelongToWorkspace(event) || !event.request_id) return;
    if (event.status && event.status !== "pending") {
      this.questionsById.delete(event.request_id);
      this.publish();
      return;
    }
    const session = this.sessions.find((item) => item.id === event.session_id);
    this.questionsById.set(event.request_id, {
      request_id: event.request_id,
      session_id: event.session_id,
      workspace_id: event.workspace_id,
      questions: (event.questions ?? []).map((question) => ({ ...question })),
      call_id: event.call_id,
      status: "pending",
      agent_name: event.agent_name ?? session?.agent_name,
    });
    this.publish();
  }

  private onQuestionResolved(event: HarnessQuestionResolvedEvent): void {
    if (!this.eventMayBelongToWorkspace(event)) return;
    this.questionsById.delete(event.request_id);
    this.publish();
  }

  private replaceSession(sessionId: string, updated: HarnessSession): void {
    const index = this.sessions.findIndex(
      (session) => session.id === sessionId,
    );
    if (index < 0) return;
    this.sessions = this.sessions.map((session, at) =>
      at === index ? updated : session,
    );
  }

  private selectSession(sessionId: string | null): void {
    if (this.activeSessionId === sessionId) return;
    if (this.activeSessionId) this.touchTranscript(this.activeSessionId);
    this.activeSessionId = sessionId;
    this.selectionGeneration += 1;
    if (sessionId) this.touchTranscript(sessionId);
    this.publish();
  }

  private touchTranscript(sessionId: string, recalculate = false): void {
    this.timeline.touch(sessionId, recalculate);
  }

  /** Selected, gated and todo-loading sessions; the timeline owns the policy. */
  private retainedTranscriptSessionIds(): Array<string | null> {
    return [
      this.activeSessionId,
      ...[...this.permissionsById.values(), ...this.questionsById.values()].map(
        (gate) => gate.session_id,
      ),
      ...this.todoFlights.keys(),
    ];
  }

  private trimInactiveTranscripts(): void {
    this.timeline.trim();
  }

  private assertLive(): void {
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
    this.todoFlights.clear();
    this.trustedChildSessionIds.clear();
    this.sendFlights.clear();
    this.createFlights.clear();
    this.readFlights.clear();
    this.unreadFlights.clear();
  }
}

const EMPTY_TODOS = Object.freeze([]) as unknown as HarnessTodo[];
const EMPTY_STEERS = Object.freeze([]) as unknown as HarnessSteer[];
const EMPTY_SCHEDULED = Object.freeze(
  [],
) as unknown as HarnessScheduledMessage[];
