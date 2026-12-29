/** Transcript caches of the harness store: loading, detail hydration and eviction. */

import { toRaw } from 'vue'

import type {
  HarnessMessage,
  HarnessPermissionRequest,
  HarnessQuestionRequest,
} from '@opencuria/chat-core/harness'
import {
  ChatTimelineController,
  StaleChatRequestError,
} from '@opencuria/chat-core/chatTimelineController'
import {
  collectDescendantSessionIds,
  collectRunningChildSessionIds,
} from '@opencuria/chat-core/harnessSubtaskActivity'
import { getHarnessPart, listHarnessParts, listHarnessTodos } from '@/services/harness.api'
import { pruneQuestionInputCaches } from '@/lib/questionInputCache'
import { filterRecord, omitKeys } from '@/lib/records'
import { loadFailure } from '@opencuria/client/failures'
import type { HarnessTimeline } from '@opencuria/client/types/harness'
import { useAuthStore } from '../auth'
import { useNotificationStore } from '../notifications'
import type { HarnessActions, HarnessState } from './state'

type Timeline = ChatTimelineController<HarnessTimeline>

/** Messages a chat opens with; older ones follow when the reader scrolls up. */
const TAIL_MESSAGES = 20
const OLDER_PAGE_MESSAGES = 50

/** Keep Vue row references reactive while the shared controller replaces snapshots. */
function publishTranscript(
  state: HarnessState,
  sessionId: string,
  messages: HarnessMessage[],
): void {
  const { messagesBySession } = state
  const current = new Map(
    (messagesBySession.value[sessionId] ?? []).map((message) => [message.id, message]),
  )
  messagesBySession.value[sessionId] = messages.map((message) => {
    const existing = current.get(message.id)
    if (!existing || existing === message) return message
    const parts = new Map(existing.parts.map((part) => [part.id, part]))
    const publishedParts = message.parts.map((part) => {
      const previous = parts.get(part.id)
      if (!previous) return part
      // Text that got lost on the way is there now.
      if (!part.missed) delete previous.missed
      return Object.assign(previous, part)
    })
    return Object.assign(existing, message, { parts: publishedParts })
  })
}

/** Selected, viewed, gated and todo-loading sessions; the timeline owns the policy. */
function retainedSessionIds(state: HarnessState): (string | null)[] {
  return [
    state.activeSessionId.value,
    state.viewingSessionId.value,
    ...Object.values(state.pendingPermissions.value).map((request) => request.session_id),
    ...Object.values(state.pendingQuestions.value).map((request) => request.session_id),
    ...state.todoFetches.keys(),
  ]
}

/** Drop everything cached for one session besides its timeline entry. */
function dropSessionCaches(state: HarnessState, sessionId: string): void {
  const { messagesBySession, todoGenerations, steerRevisions, scheduledRevisions } = state
  todoGenerations.set(sessionId, (todoGenerations.get(sessionId) ?? 0) + 1)
  state.todoFetches.delete(sessionId)
  state.loadErrors.value = omitKeys(state.loadErrors.value, sessionId)
  const messageIds = (messagesBySession.value[sessionId] ?? []).map((message) => message.id)
  state.dismissedNoticeIds.value = omitKeys(state.dismissedNoticeIds.value, ...messageIds)
  messagesBySession.value = omitKeys(messagesBySession.value, sessionId)
  state.todosBySession.value = omitKeys(state.todosBySession.value, sessionId)
  state.queuedSteers.value = omitKeys(state.queuedSteers.value, sessionId)
  steerRevisions.delete(sessionId)
  state.scheduledMessages.value = omitKeys(state.scheduledMessages.value, sessionId)
  scheduledRevisions.delete(sessionId)
}

/** Invalidate outstanding todo loads, then empty every per-session cache. */
function clearSessionCaches(state: HarnessState, clearTimeline: () => void): void {
  const { todoGenerations, todoFetches } = state
  for (const sessionId of new Set([...todoGenerations.keys(), ...todoFetches.keys()])) {
    todoGenerations.set(sessionId, (todoGenerations.get(sessionId) ?? 0) + 1)
  }
  clearTimeline()
  todoFetches.clear()
  state.loadErrors.value = {}
  state.messagesBySession.value = {}
  state.todosBySession.value = {}
  state.pendingPermissions.value = {}
  state.pendingQuestions.value = {}
  state.settledGates.clear()
  state.queuedSteers.value = {}
  state.steerRevisions.clear()
  state.scheduledMessages.value = {}
  state.scheduledRevisions.clear()
  state.dismissedNoticeIds.value = {}
  state.readFlights.clear()
}

/** The cached transcripts with their timeline controller, retention and eviction. */
function createTranscriptCache(state: HarnessState, harness: HarnessActions) {
  const { sessions, messagesBySession } = state

  function messagesFor(sessionId: string): HarnessMessage[] {
    messagesBySession.value[sessionId] ??= []
    return messagesBySession.value[sessionId]
  }

  const timeline: Timeline = new ChatTimelineController({
    load: (sessionId, range) => listHarnessParts(sessionId, undefined, range),
    tailLimit: TAIL_MESSAGES,
    pageLimit: OLDER_PAGE_MESSAGES,
    loadDetail: getHarnessPart,
    read: (sessionId) => messagesBySession.value[sessionId],
    write: (sessionId, messages) => {
      publishTranscript(state, sessionId, messages)
    },
    sessions: () => sessions.value,
    retainedSessionIds: () => retainedSessionIds(state),
    forget: forgetTranscript,
    unwrap: toRaw,
    onError: (cause, sessionId) => {
      const isShown = Boolean(messagesBySession.value[sessionId])
      const reason = loadFailure(cause, 'Could not load the chat', isShown)
      if (!reason) return
      if (isShown) useNotificationStore().error('Failed to load messages', reason)
      else state.loadErrors.value[sessionId] = reason
    },
  })

  function touchTranscript(sessionId: string, recalculateBytes = false): void {
    timeline.touch(sessionId, recalculateBytes)
  }

  function invalidatePartFetches(sessionId: string): void {
    timeline.invalidate(sessionId)
  }

  function forgetTranscript(sessionId: string): void {
    timeline.forget(sessionId)
    invalidatePartFetches(sessionId)
    dropSessionCaches(state, sessionId)
  }

  function trimInactiveTranscripts(): void {
    timeline.trim()
  }

  /** Clear transcript caches and invalidate all outstanding session fetches. */
  function clearTranscriptCaches(): void {
    clearSessionCaches(state, () => {
      timeline.clear()
    })
    harness.abandonWithdrawals()
  }

  /** Add one page of older messages in front; null when none are missing. */
  function loadOlderMessages(sessionId: string): Promise<void> | null {
    if (!timeline.hasOlder(sessionId)) return null
    return timeline.backfill(sessionId, {
      pages: 1,
      isCurrent: () => state.activeSessionId.value === sessionId,
    })
  }

  /** A turn an edit replaced; its late events must not bring it back. */
  function isDiscardedMessage(sessionId: string, messageId?: string): boolean {
    return timeline.isDiscarded(sessionId, messageId)
  }

  return {
    timeline,
    messagesFor,
    touchTranscript,
    retainedTranscriptSessionIds: () => retainedSessionIds(state),
    invalidatePartFetches,
    forgetTranscript,
    trimInactiveTranscripts,
    clearTranscriptCaches,
    loadOlderMessages,
    isDiscardedMessage,
  }
}

/** Full part details, loaded on demand for the selected chat. */
function createPartDetails(state: HarnessState, timeline: Timeline) {
  const { sessions, messagesBySession, activeSessionId, counters } = state

  function pinPartDetail(sessionId: string, partId: string, pinned: boolean): void {
    timeline.pinDetail(sessionId, partId, pinned)
  }

  function invalidatePartDetails(sessionId: string, clear = false): void {
    timeline.invalidateDetails(sessionId, clear, clear)
  }

  /** A detail request that counts only while the same chat stays selected and loaded. */
  function currentDetailRequest(sessionId: string) {
    const selection = counters.activeSelection
    const generation = timeline.generation(sessionId)
    const isCurrent = () =>
      activeSessionId.value === sessionId &&
      selection === counters.activeSelection &&
      generation === timeline.generation(sessionId) &&
      sessions.value.some((session) => session.id === sessionId)
    return { context: String(selection), isCurrent }
  }

  async function fetchPartDetail(sessionId: string, partId: string): Promise<boolean> {
    const part = messagesBySession.value[sessionId]
      ?.flatMap((message) => message.parts)
      .find((item) => item.id === partId)
    if (!part || part.detail_loaded) return Boolean(part?.detail_loaded)
    if (part.state === 'pending' || part.state === 'running') return false
    const request = currentDetailRequest(sessionId)
    try {
      await timeline.requestDetail(sessionId, partId, request)
      return true
    } catch (cause) {
      if (!request.isCurrent() || cause instanceof StaleChatRequestError) return false
      throw cause
    }
  }

  return { pinPartDetail, invalidatePartDetails, fetchPartDetail }
}

/** What a part load saw before its request, to apply the response only where it is newer. */
interface PartLoadSnapshot {
  identity: { userId: number | undefined; organizationId: string | null }
  steerRevision: number
  scheduledRevision: number
  knownGateIds: Set<string>
}

function snapshotBeforeLoad(state: HarnessState, sessionId: string): PartLoadSnapshot {
  const auth = useAuthStore()
  return {
    identity: { userId: auth.user?.id, organizationId: auth.activeOrganizationId },
    steerRevision: state.steerRevisions.get(sessionId) ?? 0,
    scheduledRevision: state.scheduledRevisions.get(sessionId) ?? 0,
    knownGateIds: new Set([
      ...Object.keys(state.pendingPermissions.value),
      ...Object.keys(state.pendingQuestions.value),
    ]),
  }
}

/** What a response tells about gates. */
interface ListedScope {
  /** The sessions whose gates it lists. */
  sessions: ReadonlySet<string>
  /** Gates known before its request: it tells nothing about newer ones. */
  known: ReadonlySet<string>
  /** Gates that are settled for good, however old the response is. */
  settled: ReadonlySet<string>
}

/** The `pending` gates after a response that lists those of `scope`. */
function withListedGates<T extends HarnessPermissionRequest | HarnessQuestionRequest>(
  pending: Readonly<Record<string, T>>,
  listed: readonly T[],
  { sessions, known, settled }: ListedScope,
): Record<string, T> {
  const next = filterRecord<T>(
    pending,
    (request, id) => !known.has(id) || !sessions.has(request.session_id),
  )
  for (const request of listed) {
    const id = request.request_id
    if (settled.has(id) || (known.has(id) && !(id in pending))) continue
    next[id] = { ...request, status: 'pending' }
  }
  return next
}

/** Transcript loads and the gate and queue snapshots their responses carry. */
function createPartLoads(state: HarnessState, harness: HarnessActions, timeline: Timeline) {
  const {
    sessions,
    messagesBySession,
    pendingPermissions,
    pendingQuestions,
    settledGates,
    steerRevisions,
    scheduledRevisions,
    loadErrors,
  } = state

  /**
   * Pending gates are listed for this session and all descendants, so the
   * response also settles subagent gates resolved while offline.
   */
  function applyListedGates(
    sessionId: string,
    response: HarnessTimeline,
    snapshot: PartLoadSnapshot,
  ): void {
    const scope = {
      sessions: new Set(collectDescendantSessionIds(sessionId, sessions.value)),
      known: snapshot.knownGateIds,
      settled: settledGates,
    }
    pendingPermissions.value = withListedGates(
      pendingPermissions.value,
      response.permissions,
      scope,
    )
    pendingQuestions.value = withListedGates(pendingQuestions.value, response.questions, scope)
    for (const scopedSessionId of scope.sessions) {
      pruneQuestionInputCaches(
        snapshot.identity,
        { workspace_id: response.session.workspace_id, session_id: scopedSessionId },
        Object.keys(pendingQuestions.value),
      )
    }
  }

  /** A socket snapshot that landed while the request was in flight is newer than the response. */
  function applyListedQueues(
    sessionId: string,
    response: HarnessTimeline,
    snapshot: PartLoadSnapshot,
  ): void {
    if ((steerRevisions.get(sessionId) ?? 0) === snapshot.steerRevision) {
      harness.setQueuedSteers(sessionId, response.steers)
    }
    if ((scheduledRevisions.get(sessionId) ?? 0) === snapshot.scheduledRevision) {
      harness.setScheduledMessages(sessionId, response.scheduled_messages)
    }
  }

  async function fetchParts(
    sessionId: string,
    hydrateChildren = true,
    refreshAfterExisting = false,
  ): Promise<void> {
    loadErrors.value = omitKeys(loadErrors.value, sessionId)
    await timeline.fetch(sessionId, {
      variant: String(hydrateChildren),
      refreshAfterExisting,
      prepare: () => {
        const snapshot = snapshotBeforeLoad(state, sessionId)
        return async (response) => {
          applyListedGates(sessionId, response, snapshot)
          applyListedQueues(sessionId, response, snapshot)
          harness.settleLoadedChat(sessionId)
          if (!hydrateChildren) return
          const childIds = collectRunningChildSessionIds(messagesBySession.value[sessionId] ?? [])
          await Promise.all(childIds.map((childId) => fetchParts(childId, false)))
        }
      },
    })
  }

  async function refreshPartsAfterIdle(sessionId: string): Promise<void> {
    await fetchParts(sessionId, true, true)
  }

  return { fetchParts, refreshPartsAfterIdle }
}

/** Todo lists, one request per session in flight; newer requests win. */
function createTodoLoads(state: HarnessState, trimInactiveTranscripts: () => void) {
  const { todosBySession, todoFetches, todoGenerations } = state

  async function fetchTodos(sessionId: string): Promise<void> {
    let flight = todoFetches.get(sessionId)
    if (!flight) {
      const generation = (todoGenerations.get(sessionId) ?? 0) + 1
      todoGenerations.set(sessionId, generation)
      flight = listHarnessTodos(sessionId)
        .then((todos) => {
          if (todoGenerations.get(sessionId) === generation) todosBySession.value[sessionId] = todos
        })
        .catch(() => {
          // A list on screen stays; the next event or reconnect brings the newest.
          if (todoGenerations.get(sessionId) === generation) todosBySession.value[sessionId] ??= []
        })
        .finally(() => {
          if (todoFetches.get(sessionId) === flight) {
            todoFetches.delete(sessionId)
            trimInactiveTranscripts()
          }
        })
      todoFetches.set(sessionId, flight)
    }
    await flight
  }

  return { fetchTodos }
}

export function createTranscripts(state: HarnessState, harness: HarnessActions) {
  const cache = createTranscriptCache(state, harness)
  return {
    ...cache,
    ...createPartDetails(state, cache.timeline),
    ...createPartLoads(state, harness, cache.timeline),
    ...createTodoLoads(state, cache.trimInactiveTranscripts),
  }
}
