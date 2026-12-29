/** State and derived views of the harness store, shared by its action modules. */

import { computed, ref } from 'vue'

import type {
  HarnessMessage,
  HarnessSessionMode,
  HarnessPermissionRequest,
  HarnessQuestionRequest,
  HarnessScheduledMessage,
  HarnessSession,
  HarnessSteer,
  HarnessTodo,
} from '@opencuria/chat-core/harness'
import type { AgentConfig } from '@opencuria/chat-core/harnessAgents'
import {
  collectAncestorSessions,
  collectDescendantSessionIds,
} from '@opencuria/chat-core/harnessSubtaskActivity'
import type { ChatTimelineController } from '@opencuria/chat-core/chatTimelineController'
import type {
  QueuedMessage,
  StopWatch,
  WithdrawalOutcome,
} from '@opencuria/chat-core/withdrawnMessages'
import type { HarnessTimeline } from '@opencuria/client/types/harness'
import type { WrittenMessage } from '../unsentMessages'

/** Generations of the session list and the selection; responses of older ones are dropped. */
interface SelectionCounters {
  activeSelection: number
  sessions: number
  /** Workspace the session list belongs to. */
  sessionsWorkspace: string | null
}

/** Requests of the session list and what keeps their answers from undoing newer state. */
function createListRequests() {
  const sessionFetches = new Map<string, Promise<boolean>>()
  /**
   * What changed in the session list since its newest request began, which the
   * answer may not know yet; null for a deleted session.
   */
  const sessionChanges = new Map<string, Partial<HarnessSession> | null>()
  /** Generations that fence stale session-list and selection responses. */
  const counters: SelectionCounters = {
    activeSelection: 0,
    sessions: 0,
    sessionsWorkspace: null,
  }
  return { sessionFetches, sessionChanges, counters }
}

export function createHarnessState() {
  const sessions = ref<HarnessSession[]>([])
  /** Messages keyed by session id. */
  const messagesBySession = ref<Record<string, HarnessMessage[]>>({})
  /** Todos keyed by session id. */
  const todosBySession = ref<Record<string, HarnessTodo[]>>({})
  /** Pending permission requests keyed by request id. */
  const pendingPermissions = ref<Record<string, HarnessPermissionRequest>>({})
  /** Pending question requests keyed by request id. */
  const pendingQuestions = ref<Record<string, HarnessQuestionRequest>>({})
  /** Requests of both kinds that are settled; a response on its way may still list them. */
  const settledGates = new Set<string>()
  /** Queued (not yet delivered) steers keyed by session id, FIFO. */
  const queuedSteers = ref<Record<string, HarnessSteer[]>>({})
  /** Messages scheduled for later keyed by session id, as the server lists them. */
  const scheduledMessages = ref<Record<string, HarnessScheduledMessage[]>>({})
  const stoppingSessionIds = ref<string[]>([])
  const activeSessionId = ref<string | null>(null)
  /** Session currently open in the chat panel; cleared when the panel unmounts. */
  const viewingSessionId = ref<string | null>(null)
  /** Chat whose composer is on screen: a session id or `newChatOf` its workspace. */
  const composerChat = ref<string | null>(null)
  const loading = ref(false)
  /** True once the initial workspace session list has resolved. */
  const sessionsLoaded = ref(false)
  /** Workspace whose initial session load completed (guards skeleton flash). */
  const sessionsLoadedWorkspace = ref<string | null>(null)
  const error = ref<string | null>(null)
  // Composer selection; empty means "no selection yet" (placeholder).
  const modelInput = ref('')
  // Reasoning effort for the next run; empty uses the model default.
  const effortInput = ref('')
  // Cached agent configs backing mode defaults.
  const agentConfigs = ref<AgentConfig[]>([])
  // True once the user manually changed model or effort.
  const composerDirty = ref(false)
  /** Message ids whose error/abort notice the user dismissed (optimistic local cache; server `notice_dismissed_at` is the source of truth). */
  const dismissedNoticeIds = ref<Record<string, true>>({})

  const todoFetches = new Map<string, Promise<void>>()
  /** Why chats without a transcript have none, by session. */
  const loadErrors = ref<Record<string, string>>({})
  const todoGenerations = new Map<string, number>()
  const readFlights = new Map<string, Promise<boolean>>()
  /**
   * Bumped whenever a session's steer queue changes. Responses that were in
   * flight while a newer socket snapshot landed must not overwrite it.
   */
  const steerRevisions = new Map<string, number>()
  /** The same guard for each session's scheduled messages. */
  const scheduledRevisions = new Map<string, number>()
  /** Sessions with a user-initiated turn request in flight (they fetch themselves). */
  const userTurnRequests = new Map<string, number>()

  return {
    sessions,
    messagesBySession,
    todosBySession,
    pendingPermissions,
    pendingQuestions,
    settledGates,
    queuedSteers,
    scheduledMessages,
    stoppingSessionIds,
    activeSessionId,
    viewingSessionId,
    composerChat,
    loading,
    sessionsLoaded,
    sessionsLoadedWorkspace,
    error,
    modelInput,
    effortInput,
    agentConfigs,
    composerDirty,
    dismissedNoticeIds,
    ...createListRequests(),
    todoFetches,
    loadErrors,
    todoGenerations,
    readFlights,
    steerRevisions,
    scheduledRevisions,
    userTurnRequests,
  }
}

export type HarnessState = ReturnType<typeof createHarnessState>

/** Selections derived from the state for the active chat. */
export function createHarnessGetters(state: HarnessState) {
  const {
    sessions,
    messagesBySession,
    todosBySession,
    pendingPermissions,
    pendingQuestions,
    queuedSteers,
    scheduledMessages,
    activeSessionId,
  } = state

  const activeSession = computed(
    () => sessions.value.find((s) => s.id === activeSessionId.value) ?? null,
  )

  const activeMessages = computed<HarnessMessage[]>(() =>
    activeSessionId.value ? (messagesBySession.value[activeSessionId.value] ?? []) : [],
  )

  const activeTodos = computed<HarnessTodo[]>(() =>
    activeSessionId.value ? (todosBySession.value[activeSessionId.value] ?? []) : [],
  )

  const activeQueuedSteers = computed<HarnessSteer[]>(() =>
    activeSessionId.value ? (queuedSteers.value[activeSessionId.value] ?? []) : [],
  )

  const activeScheduledMessages = computed<HarnessScheduledMessage[]>(() =>
    activeSessionId.value ? (scheduledMessages.value[activeSessionId.value] ?? []) : [],
  )

  const activeLineageIds = computed(() => {
    if (!activeSessionId.value) return new Set<string>()
    return new Set(collectDescendantSessionIds(activeSessionId.value, sessions.value))
  })

  const activePermissionRequests = computed<HarnessPermissionRequest[]>(() =>
    Object.values(pendingPermissions.value)
      .filter((request) => activeLineageIds.value.has(request.session_id))
      .map((request) => enrichGateAgent(request)),
  )

  const activeQuestionRequests = computed<HarnessQuestionRequest[]>(() =>
    Object.values(pendingQuestions.value)
      .filter((request) => activeLineageIds.value.has(request.session_id))
      .map((request) => enrichGateAgent(request)),
  )

  function enrichGateAgent<T extends { session_id: string; agent_name?: string }>(request: T): T {
    if (request.agent_name) return request
    const session = sessions.value.find((item) => item.id === request.session_id)
    if (!session?.agent_name) return request
    return { ...request, agent_name: session.agent_name }
  }

  /** Root → current session chain for the header breadcrumb. */
  const activeSessionLineage = computed<HarnessSession[]>(() => {
    if (!activeSessionId.value) return []
    return collectAncestorSessions(activeSessionId.value, sessions.value)
  })

  return {
    activeSession,
    activeMessages,
    activeTodos,
    activeQueuedSteers,
    activeScheduledMessages,
    activePermissionRequests,
    activeQuestionRequests,
    activeSessionLineage,
  }
}

/** Options of a user message. A steer takes the skills, and the rest when its run had ended. */
export interface SendOptions {
  mode?: HarnessSessionMode | undefined
  model?: string | undefined
  skillIds?: string[] | undefined
  reasoningEffort?: string | undefined
}

/** Actions the modules call across module boundaries, bound once all exist. */
export interface HarnessActions {
  timeline: ChatTimelineController<HarnessTimeline>
  messagesFor(sessionId: string): HarnessMessage[]
  touchTranscript(sessionId: string, recalculateBytes?: boolean): void
  trimInactiveTranscripts(): void
  forgetTranscript(sessionId: string): void
  clearTranscriptCaches(): void
  invalidatePartDetails(sessionId: string, clear?: boolean): void
  isDiscardedMessage(sessionId: string, messageId?: string): boolean
  fetchParts(
    sessionId: string,
    hydrateChildren?: boolean,
    refreshAfterExisting?: boolean,
  ): Promise<void>
  setQueuedSteers(sessionId: string, steers: HarnessSteer[]): void
  setScheduledMessages(sessionId: string, messages: HarnessScheduledMessage[]): void
  beginWithdrawal(
    sessionId: string,
    messages: readonly QueuedMessage[],
  ): (outcome: WithdrawalOutcome) => void
  beginStop: HarnessActions['beginWithdrawal']
  watchStop(sessionId: string): StopWatch
  settleLoadedChat(sessionId: string): void
  settleQueues(sessionId: string): void
  settleWithdrawn(sessionId: string): void
  abandonWithdrawals(): void
  sessionTransitioning(sessionId: string): boolean
  handsBack(sessionId: string, written: WrittenMessage): boolean
  setActiveSession(sessionId: string | null): void
  markSessionRead(sessionId: string, force?: boolean): Promise<void>
  markViewedSessionRead(): void
  trackUserTurn<T>(sessionId: string, request: () => Promise<T>): Promise<T>
  upsertSession(session: HarnessSession): boolean
  noteChange(sessionId: string, change: Partial<HarnessSession>): void
  changeSession(session: HarnessSession, change: Partial<HarnessSession>): void
  postTurn(
    sessionId: string,
    prompt: string,
    options: SendOptions,
    messageId: string,
  ): Promise<HarnessSession | null>
  stopRun(sessionId: string): Promise<void>
  handlePermissionResolved(requestId: string, decision: string): void
}
